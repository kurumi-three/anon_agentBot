"""桌宠聊天的语音交互策略：什么时候开麦、关麦、把听到的话发出去。

不含 Qt：麦克风设备、三个定时器和界面效果都由聊天面板注入（见 VoiceUi），
所以这里的分支可以用假设备、假定时器和假时钟直接测。

覆盖的流程：工具确认（打字发的请求不开麦，强确认语音要念数字）、常驻监听与
唤醒词、朗读期间的打断（barge-in）、免唤醒续聊窗口、续说合并、失败退避重连。
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from personai.common.log import get_logger
from personai.desktop.chat_rendering import compact_label

_log = get_logger("voice_flow")

_SENT_END = "，。！？、,.!?;；:：…"
# 续说合并的总封顶:一直断断续续说也不能无限攒下去,到点先发出去
MERGE_MAX_HOLD_SECONDS = 12.0


def join_speech_fragments(prev: str, nxt: str) -> str:
    """把同一句话被切开的两段语音拼回去。

    Paraformer 一般不带标点、Whisper 带,所以两种都要照顾:前段已有结尾标点就
    直接接;两侧都是中日韩字符时补一个逗号(保留停顿感,又不臆造句末语气);
    其余情况(英文/数字混说)用空格。
    """
    a = (prev or "").strip()
    b = (nxt or "").strip()
    if not a:
        return b
    if not b:
        return a
    if a[-1] in _SENT_END:
        return a + b
    if "一" <= a[-1] <= "鿿" and "一" <= b[0] <= "鿿":
        return a + "，" + b
    return a + " " + b


@dataclass(frozen=True)
class VoiceUi:
    """聊天面板提供给语音流程的界面操作。"""

    set_status: Callable[[str], None]
    sync_controls: Callable[[], None]  # 按当前录音/识别/确认状态刷新输入框和按钮
    focus_input: Callable[[], None]
    is_busy: Callable[[], bool]
    send: Callable[[str], None]  # 把一句口述作为用户消息发出去
    restore_input: Callable[[str], None]  # 发不出去时把这句话放回输入框
    show_question: Callable[[str], None]  # 确认问题，显示成桌宠气泡
    show_answer: Callable[[str], None]  # 用户对确认问题的回答，显示成用户气泡
    speak: Callable[[str], None]  # 念出确认问题或补问
    voice_started: Callable[[], None]  # 要开始录用户说话了：先停掉桌宠朗读
    show_recording: Callable[[bool], None]  # 麦克风按钮的录音外观
    show_input_mode: Callable[[bool], None]  # True = 文字输入，False = 语音输入


class VoiceFlow:
    """一个聊天面板的语音状态。只在 UI 线程调用；worker 线程只读 last_input_via_voice。

    timers 是三个单发/轮询定时器（有 start(ms=None) 与 stop()），超时分别接到
    start_listening、flush_merge、tick_confirm；make_device 创建麦克风设备并把
    它的信号接到 on_* 方法；confirmations 返回当前的会话桥，用来生成和判定确认。
    """

    def __init__(
        self,
        *,
        ui: VoiceUi,
        config: Callable[[], dict],
        make_device: Callable[[], Any],
        confirmations: Callable[[], Any],
        listen_timer: Any,
        merge_timer: Any,
        confirm_timer: Any,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self._ui = ui
        self._config = config
        self._make_device = make_device
        self._confirmations = confirmations
        self._listen_timer = listen_timer
        self._merge_timer = merge_timer
        self._confirm_timer = confirm_timer
        self._clock = clock or (lambda: time.monotonic())
        self.device = None
        self.closed = False
        self.recording = False
        self.recognizing = False
        # 当前这段录音是常驻监听(True)还是手动听写/确认直录(False)
        self.background = False
        self.suspended = False
        # 本次会话中用户选择打字后，不允许回复/朗读/重试定时器自动开麦。
        # 与 TTS 的临时暂停分开：仅点击麦克风才解除，不改全局语音配置。
        self.typed = False
        # 最后一条用户消息是口述还是打字:对话习惯统计据此推断偏好
        # (语音用户听大段文字尤其痛苦,回复该更短更口语)
        self.last_input_via_voice = False
        # 桌宠正在朗读:此时监听切到「KWS 门」模式,喊唤醒词可打断它说话
        self.tts_speaking = False
        # 语音连续失败次数,用于退避重连;一旦真的收到音频就清零
        self._fail_streak = 0
        # 唤醒后续窗口:叫过一次唤醒词/桌宠刚说完话后的一段时间内,
        # 常驻监听不再要求唤醒词,可以直接连续对话
        self._followup_until = 0.0
        # 续说合并:识别出一段后先攒住不发,窗口内用户又说了就拼成一句。
        # 端点检测再宽也只能等固定时长,超时仍会切段;这层保证切段不等于发两条。
        self._merge_pending = ""
        self._merge_started_at = 0.0
        self._merge_force_flush = False
        self._merge_checkin_only = False
        # 待确认的工具调用。{"box":…, "evt":…, "reprompted":bool, "interaction":…}
        self._confirm: Optional[dict] = None

    # —— 设备与生命周期 ——

    def ensure_device(self):
        if self.closed:
            return None
        if self.device is not None:
            return self.device
        try:
            self.device = self._make_device()
            return self.device
        except Exception as e:  # noqa: BLE001
            self.on_failed(f"语音输入不可用：{e}")
            return None

    def shutdown(self) -> None:
        """应用退出：停监听、作废待确认、释放麦克风。"""
        if self.closed:
            return
        self.closed = True
        self.suspended = True
        self.background = False
        for timer in (self._listen_timer, self._merge_timer, self._confirm_timer):
            timer.stop()
        self._merge_pending = ""
        self._followup_until = 0.0
        if self._confirm is not None:
            self._confirm["box"]["expired"] = True
            self._confirm["evt"].set()
            self._confirm = None
        if self.device is not None:
            self.device.cancel()

    # —— 输入方式 ——

    def select_typed(self) -> None:
        """明确选择文字输入；停止当前语音及排队的自动监听。"""
        self.typed = True
        self.mark_typed_turn()
        self._listen_timer.stop()
        self.cancel_merge()
        self.background = False
        if self.device is not None:
            self.device.cancel()
        self._ui.show_input_mode(True)

    def mark_typed_turn(self) -> None:
        """这一轮是打字发的：不算口述，也不留免唤醒窗口。"""
        self.last_input_via_voice = False
        self._followup_until = 0.0

    def release_for_turn(self) -> None:
        """一轮对话开始发送：作废攒住的片段，停掉后台监听，思考期间不占麦克风。"""
        # 已经在发了,攒住的语音片段作废(flush_merge 走到这里时缓冲已清空)
        self.cancel_merge()
        if self.device is not None and self.device.is_recording:
            self.background = False
            self.device.cancel()

    def submit(self, text: str) -> bool:
        """发送一句口述。忙碌/空文本时返回 False。"""
        value = (text or "").strip()
        # 有待语音确认的工具调用时，这句话是「可以/不行」的回答，不是新消息
        if value and self.resolve_confirm(value, voice=True):
            return True
        blocking_recording = self.recording and not self.background
        if self._ui.is_busy() or blocking_recording or self.recognizing or not value:
            return False
        self.last_input_via_voice = True
        self._ui.send(value)
        return True

    def toggle_mic(self) -> None:
        if self._ui.is_busy() or self.recognizing:
            return
        if not self._config().get("speechInputEnabled", True):
            self._ui.set_status("语音输入已在设置中关闭")
            return
        speech = self.ensure_device()
        if speech is None:
            return
        self.typed = False
        self._ui.show_input_mode(False)
        if speech.is_recording:
            # 用户主动点按钮时按普通听写处理，不要求唤醒词。
            # 手动收尾是「我说完了」的明确信号,识别出来直接发,不进合并窗口。
            self.background = False
            self._merge_force_flush = True
            speech.stop_and_transcribe()
            return
        self.background = False
        self._ui.voice_started()
        _log.info("手动开麦(麦克风按钮)")
        speech.start_recording()

    # —— 工具确认（工具调用需要用户点头时，桌宠口头问、用户口头/打字答）——

    @property
    def confirm_pending(self) -> bool:
        return self._confirm is not None

    def begin_confirm(self, interaction: object, box: dict, evt) -> None:
        """收到 worker 的确认请求 → 显示并念出问题，开始轮询要不要开麦听回答。"""
        if self.closed or box.get("expired"):
            box["expired"] = True
            evt.set()
            return
        interaction = interaction if isinstance(interaction, dict) else {}
        confirmations = self._confirmations()
        question = confirmations.confirmation_question(interaction)
        strong = confirmations.confirmation_requires_passphrase(interaction)
        # 先登记再出气泡：待确认期间旧气泡暂停淡出，问题出现时它们还在
        self._confirm = {"box": box, "evt": evt, "reprompted": False, "interaction": interaction}
        self._ui.show_question(question)
        _log.info(
            "工具确认: 上一句来自%s, 打字模式=%s",
            "语音" if self.last_input_via_voice else "打字",
            self.typed,
        )
        if self.last_input_via_voice:
            if strong:
                self._ui.set_status("等待你念出那三个数字（或打字回答）")
            else:
                self._ui.set_status("等待你回答：可以 / 不行（说出来或打字都行）")
        else:
            self._ui.set_status("等待你回答：在输入框打 可以 / 不行 后回车")
        self._ui.sync_controls()
        # 发消息时输入框被禁用过,Qt 会把焦点挪到旁边的按钮上;
        # 不拉回来的话用户敲的「可以」不进输入框,回车还会按到停止键
        self._ui.focus_input()
        self._ui.speak(question)
        self._confirm_timer.start()

    def confirm_listens_by_voice(self) -> bool:
        """确认回答要不要开麦听:只有这句请求本身是口述的才听。

        原先只看「打字模式」标记,它在某些路径下会被清掉,结果打字发的
        导入请求也会莫名开麦。改成看请求的来源:打字发的就等打字回答。
        """
        if self.typed or not self.last_input_via_voice:
            return False
        return bool(self._config().get("speechInputEnabled", True))

    def tick_confirm(self) -> None:
        """轮询：TTS 念完且没在录音时，开一段直录来听回答；worker 超时则收尾。

        不依赖「TTS 结束」信号：TTS 失败/被关时它不会来，轮询两种情况都覆盖。
        """
        pending = self._confirm
        if pending is None:
            self._confirm_timer.stop()
            return
        if pending["box"].get("expired"):
            # worker 已按超时拒绝并继续了，这边只收尾
            self.clear_confirm()
            self._ui.set_status("确认超时，已按拒绝处理" if pending["box"].get("timeout") else "确认已结束")
            return
        if (
            self.suspended  # 桌宠还在念问题（无 barge-in 的暂停路径）
            or self.tts_speaking  # barge-in 路径:同样等它念完再听
            or self.recognizing
        ):
            return
        if not self.confirm_listens_by_voice():
            return  # 打字发的请求 / 语音输入关着：等打字回答或超时
        speech = self.ensure_device()
        if speech is None:
            return
        if speech.is_recording:
            # 空转在纯唤醒门后听不到「可以」——换成免门直录;
            # 已在录用户说话时别打断
            if not getattr(speech, "ungated_vad_open", False) and not getattr(
                speech, "is_capturing", False
            ):
                self.background = False
                speech.cancel()
                _log.info("工具确认开麦(替换常驻监听)")
                speech.start_recording()
            return
        _log.info("工具确认开麦(听「可以/不行」)")
        speech.start_recording()

    def resolve_confirm(self, text: str, *, voice: bool = False) -> bool:
        """把一句回答交给待确认项。返回 True 表示这句话已被确认流程消费。

        voice=True 是语音识别的结果；强确认（开能力/控界面/注入升格）时
        要跟念数字，打字回答不做口令校验（打字本身就证明人在场）。
        """
        pending = self._confirm
        if pending is None:
            return False
        if pending["box"].get("expired"):
            self.clear_confirm()
            self._ui.set_status("刚才的确认已超时，这句话没有生效")
            return True
        interaction = pending.get("interaction")
        confirmations = self._confirmations()
        approval = confirmations.confirmation_reply(text, interaction, voice=voice)
        if approval is None:
            # 听不清/反问：安全默认不放行；只补问一次，之后继续听直到超时
            if not pending["reprompted"]:
                pending["reprompted"] = True
                self._ui.speak(confirmations.confirmation_reprompt(interaction))
            if confirmations.confirmation_requires_passphrase(interaction):
                self._ui.set_status("没听清…请念出那三个数字")
            else:
                self._ui.set_status("没听清…请回答 可以 / 不行")
            return True
        pending["box"]["approval"] = approval
        pending["evt"].set()
        self.clear_confirm()
        self._ui.show_answer(text)
        approved = approval.get("decision") == "approve"
        self._ui.set_status("好，这就去开" if approved else "好，不动它")
        return True

    def clear_confirm(self) -> None:
        self._confirm = None
        self._confirm_timer.stop()
        if self.device is not None and (self.device.is_recording or self.device.is_recognizing):
            self.device.cancel()
        self._ui.sync_controls()

    # —— 常驻监听与朗读 ——

    def always_listening_enabled(self) -> bool:
        if self.closed or self.typed:
            return False
        cfg = self._config()
        return bool(
            cfg.get("speechInputEnabled", True)
            and cfg.get("speechAlwaysListeningEnabled", False)
        )

    def schedule_listening(self, delay_ms: int = 450) -> None:
        if self.closed:
            return
        if not self.always_listening_enabled() or self.suspended:
            return
        self._listen_timer.start(max(0, int(delay_ms)))

    def start_listening(self) -> None:
        if self.closed:
            return
        if (
            not self.always_listening_enabled()
            or self.suspended
            or self._ui.is_busy()
            or self.recording
            or self.recognizing
        ):
            return
        speech = self.ensure_device()
        if speech is None:
            return
        self.background = True
        # 续聊/续说仍架 KWS(电视/旁人不能只靠能量进 ASR),同时打开近讲能量门:
        # 用户接话不用再喊名字,但远场环境音过不了更高的起说门。
        # 桌宠朗读时绝不开近讲门,否则扬声器会自我打断。
        skip_gate = (self.in_followup() or bool(self._merge_pending)) and not self.tts_speaking
        if not speech.start_recording(wait_forever=True, skip_wake_gate=skip_gate):
            self.background = False
            self.schedule_listening(1500)

    def on_tts_state(self, speaking: bool) -> None:
        """桌宠开口/闭嘴时由 window_pet 调用。

        说话期间不再一刀切静音麦克风:KWS 模型可用时保持带门监听,
        用户喊唤醒词就能打断朗读直接说下一句(voice_detected →
        voice_recording_started → window_pet 停 TTS,命令继续录完转写)。
        KWS 不可用时退回旧的暂停策略——没有声学门,扬声器里桌宠自己的
        声音会触发人声检测,把自己打断。
        """
        if self.closed:
            return
        if speaking:
            if self._barge_in_available():
                self.tts_speaking = True
                self._restart_listening_for_barge_in()
            else:
                self.set_suspended(True)
            return
        self.tts_speaking = False
        if self.suspended:
            self.set_suspended(False)
            return
        # barge-in 路径正常收尾:开免唤醒窗口;若监听还空转在纯唤醒门后,
        # 重启成「带门 + 近讲能量门」让用户可以直接接话。正在录用户命令时绝不动它。
        self.arm_reply_followup()
        speech = self.device
        if (
            speech is not None
            and speech.is_recording
            and not getattr(speech, "ungated_vad_open", False)
            and not getattr(speech, "is_capturing", False)
            and self.in_followup()
        ):
            self.background = False
            speech.cancel()
        self.schedule_listening(250)

    def _barge_in_available(self) -> bool:
        """朗读期间继续监听是否安全:必须有 KWS 声学门,否则会自我打断。"""
        if self.typed:
            return False
        cfg = self._config()
        if not bool(cfg.get("speechBargeInEnabled", True)):
            return False
        if not (
            cfg.get("speechInputEnabled", True)
            and cfg.get("speechAlwaysListeningEnabled", False)
        ):
            return False
        if not bool(cfg.get("speechWakeWordRequired", True)):
            return False
        try:
            from personai.speech.speech_input import resolve_kws_model_dir

            return resolve_kws_model_dir() is not None
        except Exception:  # noqa: BLE001
            return False

    def _restart_listening_for_barge_in(self) -> None:
        """朗读开始:确保监听在跑、带 KWS 门且近讲能量门已关。

        近讲门还开着时扬声器里桌宠自己的声音会被当成用户说话,必须重启成纯唤醒门。
        """
        if self.typed:
            return
        speech = self.ensure_device()
        if speech is None or speech.is_recognizing:
            return
        if speech.is_recording:
            if getattr(speech, "kws_armed", False) and not getattr(
                speech, "ungated_vad_open", False
            ):
                return  # 已经是纯唤醒门监听,正合适
            self.background = False
            speech.cancel()
        self._listen_timer.stop()
        self.background = True
        if not speech.start_recording(wait_forever=True, skip_wake_gate=False):
            self.background = False

    def set_suspended(self, suspended: bool) -> None:
        """桌宠朗读期间暂停常驻监听，结束后自动恢复。"""
        self.suspended = bool(suspended)
        if suspended:
            self._listen_timer.stop()
            self.background = False
            if self.device is not None:
                self.device.cancel()
        else:
            # 桌宠刚说完话 → 用户很可能要接话,开一段免唤醒窗口
            self.arm_reply_followup()
            self.schedule_listening(300)

    # —— 唤醒后续窗口 ——

    def _followup_seconds(self) -> float:
        """免唤醒窗口时长(秒)。0 = 关闭,回到每句都要唤醒词。"""
        try:
            return max(0.0, float(self._config().get("speechFollowupSeconds", 8)))
        except (TypeError, ValueError):
            return 8.0

    def arm_followup(self) -> None:
        seconds = self._followup_seconds()
        if seconds > 0:
            self._followup_until = self._clock() + seconds

    def arm_reply_followup(self) -> None:
        """回复/朗读结束不等于语音唤醒；仅口述对话允许免唤醒续聊。"""
        if self.last_input_via_voice:
            self.arm_followup()
        else:
            self._followup_until = 0.0

    def in_followup(self) -> bool:
        return self._clock() < self._followup_until

    # —— 续说合并 ——

    def _merge_window_seconds(self) -> float:
        """识别完成后再等多久确认用户说完。0 = 关闭,识别完立刻发。"""
        try:
            value = float(self._config().get("speechMergeWindowSeconds", 0.9))
        except (TypeError, ValueError):
            return 0.9
        return max(0.0, min(value, 5.0))

    def flush_merge(self) -> None:
        """把攒住的语音片段作为一条消息发出去。"""
        if self.closed:
            return
        speech = self.device
        if speech is not None and (
            speech.is_recognizing or getattr(speech, "is_capturing", False)
        ):
            # 用户的续说正在录音/转写,等它落地拼上再发,否则上半句先跑了
            self._merge_timer.start(200)
            return
        self._merge_timer.stop()
        text = self._merge_pending.strip()
        self._merge_pending = ""
        self._merge_started_at = 0.0
        self._merge_force_flush = False
        self._merge_checkin_only = False
        if not text:
            return
        self._ui.set_status(f"听到：{compact_label(text, 28)}")
        if not self.submit(text):
            self._ui.restore_input(text)
            self.schedule_listening()

    def cancel_merge(self) -> None:
        """丢弃攒住的片段(用户改用打字/清空对话等)。"""
        self._merge_timer.stop()
        self._merge_pending = ""
        self._merge_started_at = 0.0
        self._merge_force_flush = False
        self._merge_checkin_only = False

    # —— 设备回调 ——

    def on_recording_changed(self, recording: bool) -> None:
        self.recording = recording
        self._ui.show_recording(recording)
        self._ui.set_status("正在听…说完停顿会自动发送" if recording else "录音结束")
        self._ui.sync_controls()

    def on_recognizing_changed(self, recognizing: bool) -> None:
        self.recognizing = recognizing
        if recognizing:
            self._ui.set_status("正在识别语音…")
        self._ui.sync_controls()

    def on_transcribed(self, text: str) -> None:
        if self.closed or self.typed:
            return
        was_always = self.background
        self.background = False
        # 真的把一句话录完并转写出来了 = 链路确实通,解除退避,
        # 否则一次偶发失败会让语音越退越久再也回不来
        self._fail_streak = 0
        _log.info("语音识别完成（%d 字，常驻=%s）", len(text), was_always)
        if was_always:
            from personai.speech.speech_input import extract_wake_command

            cfg = self._config()
            words = cfg.get("speechWakeWords") or ["小喵", "悠小喵"]
            if isinstance(words, str):
                words = [x.strip() for x in words.replace("，", ",").split(",")]
            # KWS 声学唤醒已确认、或还在免唤醒窗口内时,不再做文本门槛:
            # 用户叫过一次之后的连续对话不需要每句都带唤醒词
            wake_confirmed = bool(
                self.device is not None
                and getattr(self.device, "last_cycle_wake_confirmed", False)
            )
            command = extract_wake_command(
                text,
                [str(x) for x in words],
                required=bool(cfg.get("speechWakeWordRequired", True))
                and not wake_confirmed
                and not self.in_followup()
                # 正攒着上半句 → 这一段是同一句话的续说,不该再要唤醒词
                and not self._merge_pending,
            )
            if command is None:
                _log.info("常驻语音未命中唤醒词，忽略")
                self._ui.set_status("常驻监听中 · 说“小喵”唤醒")
                self.schedule_listening(250)
                return
            # 命中一句有效对话 → 窗口续期,后面还可以继续直接说
            self.arm_followup()
            text = command

        # 只说了唤醒词的合成招呼:后面真说了内容就替换掉它,别拼成「你在吗？，…」
        was_checkin = bool(
            self.device is not None and getattr(self.device, "last_cycle_checkin", False)
        )
        window = self._merge_window_seconds()
        force = self._merge_force_flush
        self._merge_force_flush = False
        # 手动听写(非常驻循环)结束后麦克风已停,攒着只会白等;
        # 待确认的「可以/不行」也要立刻生效,不能攒
        if window <= 0 or force or not was_always or self._confirm is not None:
            self._merge_pending = (
                text
                if was_checkin or not self._merge_pending
                else join_speech_fragments(self._merge_pending, text)
            )
            self.flush_merge()
            return

        if not self._merge_pending or self._merge_checkin_only:
            self._merge_pending = text
        elif was_checkin:
            pass  # 攒着真内容时又来个合成招呼 → 忽略
        else:
            self._merge_pending = join_speech_fragments(self._merge_pending, text)
        self._merge_checkin_only = was_checkin
        if not self._merge_started_at:
            self._merge_started_at = self._clock()
        self._ui.set_status(f"听到：{compact_label(self._merge_pending, 24)}…还在听")
        # 合并窗口最长封顶,避免用户一直断续说导致永远不发
        if self._clock() - self._merge_started_at >= MERGE_MAX_HOLD_SECONDS:
            self.flush_merge()
            return
        self._merge_timer.start(int(window * 1000))
        # 立刻把麦克风拉起来,否则用户接的话会掉在重启监听的空档里
        self.schedule_listening(120)

    def on_failed(self, error: str) -> None:
        if self.closed:
            return
        was_always = self.background
        self.background = False
        self.recording = False
        self.recognizing = False
        self._ui.show_recording(False)
        self._ui.set_status(error)
        self._ui.sync_controls()
        if not was_always:
            return
        # 退避重连:连续失败时越等越久。曾经因为一个误报的掉线判定,
        # 出现「每秒重建一次麦克风 + KWS」的风暴(实测 107 次),把 GUI 线程
        # 打满,33ms 渲染定时器直接饿死——表现是"立绘不动了"。
        # 判定逻辑本身已修,但任何成因的风暴都不该再拖垮界面。
        self._fail_streak += 1
        delay = min(800 * (2 ** (self._fail_streak - 1)), 30_000)
        if self._fail_streak > 1:
            _log.warning(
                "语音连续失败 %d 次,退避 %.1f 秒后重试:%s",
                self._fail_streak,
                delay / 1000,
                error,
            )
        self.schedule_listening(delay)
