"""Model profile: what one Live2D model can do, read from its own files.

The pet speaks in intents (emotion words, head angles, mouth). This module
maps them onto whatever a model actually ships, so a new model needs no code:

- motion groups present in model3.json;
- expressions (exp3) matched by name, or toggle parameters (0..1 switches
  that riggers expose instead of expressions) matched by display name;
- head/body angles. Some rigs drive ParamAngle* from physics; writing those
  directly fights the simulation, so the profile targets the physics input
  that feeds them instead.

Pure file parsing, no Qt or Live2D runtime. A user override file in the model
folder replaces individual guesses.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import Optional

from personai.common.log import get_logger

_log = get_logger("live2d_profile")

OVERRIDE_FILE = "personai-profile.json"

# Cubism standard angle channels and the full deflection the pet uses for them.
ANGLE_CHANNELS = ("ParamAngleX", "ParamAngleY", "ParamAngleZ",
                  "ParamBodyAngleX", "ParamBodyAngleY", "ParamBodyAngleZ")
EYE_CHANNELS = ("ParamEyeBallX", "ParamEyeBallY")
MOUTH_CHANNEL = "ParamMouthOpenY"

# Display-name keywords per emotion, most specific first. Shared by exp3 names
# and toggle parameters; a model may name the same face either way. Exact
# combination names come first so models that ship them keep their best face.
EMOTION_KEYWORDS: dict[str, tuple[str, ...]] = {
    "开心": ("笑", "星星眼", "开心", "高兴", "smile", "happy"),
    "生气": ("组合1 生气", "生气", "黑脸", "怒", "angry"),
    "喜欢": ("组合2 爱心", "爱心", "喜欢", "love", "heart"),
    "害羞": ("脸红", "害羞", "红晕", "blush", "shy"),
    "难过": ("哭", "泪", "难过", "sad", "cry", "tear"),
    "惊讶": ("颤抖嘴", "惊", "圈圈眼", "晕晕", "surprise"),
    "无奈": ("流汗", "冷汗", "扶脸", "无奈", "sweat"),
    "得意": ("比耶", "得意", "前倾", "proud"),
    "疲惫": ("黑眼圈", "屑屑眼", "累", "困", "tired"),
    "调皮": ("吐舌", "> <", "><", "调皮", "tongue"),
    "平静": (),
}

_STANDARD_PREFIXES = ("ParamAngle", "ParamBody", "ParamEye", "ParamBrow", "ParamMouth", "ParamBreath",
                      "ParamHair", "ParamArm", "ParamHand", "ParamShoulder")

# Candidate expressions that control built-in watermarks.
# Most Bilibili / VTS rigs (e.g. 悠小喵, 14酱) hide the giant showcase watermark when
# "水印开关" / "关闭水印" is ON (Param=1). Live2DRenderer also probes pixel alpha at
# load time and automatically drops any watermark expression whose activation increases
# opaque pixels (in case a rig wired 1 = show watermark).
WATERMARK_EXPRESSIONS = ("关闭水印", "水印开关", "去水印", "隐藏水印")

_VTS_INPUT_TO_STANDARD: dict[str, str] = {
    "FaceAngleX": "ParamAngleX",
    "FaceAngleY": "ParamAngleY",
    "FaceAngleZ": "ParamAngleZ",
    "EyeRightX": "ParamEyeBallX",
    "EyeLeftX": "ParamEyeBallX",
    "EyeRightY": "ParamEyeBallY",
    "EyeLeftY": "ParamEyeBallY",
    "MouthOpen": "ParamMouthOpenY",
}

# Keywords that mark an expression as an outfit/accessory/prop switch even if its
# name happens to contain an emotion word (e.g. "爱心发夹", "星星眼镜").
TOGGLE_EXPRESSION_KEYWORDS = (
    "隐藏", "开关", "外套", "帽", "发夹", "耳", "眼镜", "口罩", "披风", "翅膀",
    "服装", "衣服", "发型", "换装", "看手机", "玩手机", "记笔记", "手柄", "抱枕", "水印",
)
WORKING_EXPRESSION_KEYWORDS = ("记笔记", "笔记", "写字", "工作", "打字", "看书", "学习")
IDLE_PROP_EXPRESSION_KEYWORDS = ("看手机", "玩手机", "手机", "喝茶", "喝水", "手柄")


@dataclass
class ModelProfile:
    path: str = ""
    motion_groups: tuple[str, ...] = ()
    expressions: tuple[str, ...] = ()
    # emotion -> ("expression", name) | ("params", {param: value})
    emotions: dict[str, tuple[str, object]] = field(default_factory=dict)
    # Standard channel -> parameter actually written (itself or its physics input).
    channels: dict[str, str] = field(default_factory=dict)
    part_names: dict[str, str] = field(default_factory=dict)
    # Parameter id -> display name, straight from cdi3; empty when the model has none.
    param_names: dict[str, str] = field(default_factory=dict)
    # Intent -> motion group resolved from the model's own group names.
    motion_map: dict[str, str] = field(default_factory=dict)
    persistent_expressions: tuple[str, ...] = ()
    # User-toggleable outfit / accessory / prop / watermark expressions from exp3.
    toggle_expressions: tuple[str, ...] = ()
    working_expression: Optional[str] = None
    idle_prop_expression: Optional[str] = None
    notes: tuple[str, ...] = ()

    def channel(self, standard: str) -> Optional[str]:
        return self.channels.get(standard)

    def emotion(self, emotion: str):
        return self.emotions.get(emotion)

    def summary(self) -> dict:
        """JSON-safe description for diagnostics and the admin page."""
        return {
            "motionGroups": list(self.motion_groups),
            "motionMap": dict(self.motion_map),
            "expressions": list(self.expressions),
            "toggles": list(self.toggle_expressions),
            "emotions": {key: {"kind": kind, "target": target}
                         for key, (kind, target) in self.emotions.items()},
            "channels": dict(self.channels),
            "notes": list(self.notes),
        }

    def capabilities(self) -> dict:
        """What the pet can actually do with this model, for the library page.

        Counts rather than lists: the page shows "动作 2 组（覆盖 7 种触发）· 表情 1 个",
        and only ``summary()`` carries the names when someone asks for details.
        """
        return {
            "motionGroups": len(self.motion_groups),
            "motions": len(self.motion_map),
            "expressions": len(self.expressions),
            "emotions": len(self.emotions),
            "toggles": len(self.toggle_expressions),
            # Intents the pet cannot satisfy with this model. Non-empty means the group
            # names were unreadable, so the user is the only one who knows the answer.
            "unadapted": [i for i in MOTION_INTENTS if i not in self.motion_map],
            "mouth": bool(self.channels.get(MOUTH_CHANNEL)),
            "gaze": bool(self.channels.get("ParamEyeBallX")),
            # Without cdi3 the channel names are only Cubism standard guesses, so the
            # page must not promise lip-sync that the model might silently drop.
            "verified": bool(self.param_names),
        }


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 - missing or broken side files only reduce capability
        return {}


def _first(keywords: tuple[str, ...], candidates: list[str], labels: dict[str, str] | None = None) -> Optional[str]:
    """Earliest keyword wins, so exact known names outrank loose matches."""
    for keyword in keywords:
        for candidate in candidates:
            if keyword.lower() in (labels or {}).get(candidate, candidate).lower():
                return candidate
    return None


def _toggle_name(name: str) -> str:
    """Strip numbering such as "7. 脸红" used by key-style rigs."""
    return re.sub(r"^\s*\d+\s*[.、:：]\s*", "", name or "").strip()


def _is_emotion_expression_name(name: str) -> bool:
    low = (name or "").lower()
    return any(
        kw.lower() in low
        for keywords in EMOTION_KEYWORDS.values()
        for kw in keywords
    )


def _is_explicit_toggle_name(name: str) -> bool:
    low = (name or "").lower()
    return any(kw.lower() in low for kw in TOGGLE_EXPRESSION_KEYWORDS)


# The pet asks for intents; models name their motion groups freely (Idle / idle_01 /
# 待机 / tap_body / m01 …). Keywords per intent, most specific first, matched against
# the group name with separators and case folded away. A model that only ships one
# group still gets that group for every intent; a model with nothing playable gets
# no mapping at all, which surfaces as "no motion" instead of a missing-group error.
MOTION_INTENT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "waving": ("wav", "bye", "hello", "greet", "招呼", "挥手"),
    "cheerful": ("happy", "joy", "smile", "cheer", "fun", "开心", "高兴", "笑"),
    "serious": ("serious", "talk", "speak", "speech", "angry", "认真", "生气"),
    "shy": ("shy", "blush", "embarrass", "害羞", "脸红"),
    "thinking": ("think", "思考"),
    "idle": ("idle", "wait", "stand", "loop", "breath", "default", "待机", "呼吸"),
}

# All intents the pet can ask for. "tap" is the click reaction and has no
# keyword list of its own: it is claimed from whatever groups the model has left.
MOTION_INTENTS: tuple[str, ...] = ("idle", "thinking", "waving", "cheerful", "serious", "shy", "tap")

# Order used when narrowing groups down to one: the longer an intent reads as
# "just standing there", the later it settles. Keeps a decorative group from
# being claimed as idle.
_MOTION_FALLBACK_ORDER = ("idle", "thinking", "waving", "cheerful", "serious", "shy")

# Longest-first secondary match. Deliberately loose ("tap", "touch") because a
# click on the pet is exactly the case where any reaction beats none.
_SECONDARY_KEYWORDS: tuple[str, ...] = (
    "tap", "touch", "poke", "headpat", "pat", "click", "触摸", "点击", "摸",
)


def _motion_terms(name: str) -> str:
    """Separator/case folded group name, so idle_01 and Idle-01 match the same word."""
    return re.sub(r"[\s_\-.]+", "", name or "").lower()


def resolve_motion_map(groups: tuple[str, ...] | list[str]) -> dict[str, str]:
    """Intent -> group, derived from the model's own group names.

    Pure and side-effect free so it can be unit tested against synthetic models.
    """
    names = [str(g) for g in groups or () if str(g or "").strip()]
    if not names:
        return {}
    folded = {g: _motion_terms(g) for g in names}

    claimed: dict[str, str] = {}
    taken: set[str] = set()
    for intent in _MOTION_FALLBACK_ORDER:
        keywords = MOTION_INTENT_KEYWORDS.get(intent, ())
        best = next((g for keyword in keywords
                     for g in names
                     if keyword in folded[g] and g not in taken), None)
        if best is not None:
            claimed[intent] = best
            taken.add(best)

    # A click should do something: use any unclaimed contact-style group, then any
    # unclaimed group at all (a model often ships just "Idle" + one action).
    remaining = [g for g in names if g not in taken]
    if remaining:
        tap = next((g for keyword in _SECONDARY_KEYWORDS
                    for g in remaining if keyword in folded[g]), remaining[0])
        claimed.setdefault("tap", tap)
        taken.add(tap)
        for intent in ("cheerful", "waving", "shy"):
            if intent not in claimed:
                claimed[intent] = tap

    # Intents the model has nothing distinct for reuse idle, so the pet keeps
    # moving instead of freezing; strictly read-only w.r.t. the claimed map.
    _fill_from_idle(claimed)
    return claimed


def _fill_from_idle(motion_map: dict[str, str], *, keep: set[str] = frozenset()) -> None:
    """Point unclaimed intents at the idle group so the pet never freezes.

    ``keep`` holds intents the user handled himself (set or explicitly nulled) and
    must be left exactly as he left them.
    """
    idle = motion_map.get("idle")
    if idle is None:
        return
    for intent in _MOTION_FALLBACK_ORDER:
        if intent not in keep:
            motion_map.setdefault(intent, idle)


def _physics_inputs(physics: dict) -> dict[str, str]:
    """Standard angle output -> the single physics input that drives it.

    Only single-input settings qualify: then the input alone decides the head
    angle and writing it moves the head the way a face tracker would. The
    output is roughly proportional (a ±30 input gave ±28 on a tested rig).
    """
    result: dict[str, str] = {}
    for setting in physics.get("PhysicsSettings") or []:
        inputs = setting.get("Input") or []
        if len(inputs) != 1:
            continue
        source = (inputs[0].get("Source") or {}).get("Id")
        for output in setting.get("Output") or []:
            target = (output.get("Destination") or {}).get("Id")
            if target in ANGLE_CHANNELS and isinstance(source, str) and source != target:
                result[target] = source
    return result


def _physics_outputs(physics: dict) -> set[str]:
    return {(o.get("Destination") or {}).get("Id")
            for s in physics.get("PhysicsSettings") or [] for o in s.get("Output") or []}


def _load_vtube_sidecar(model_path: Path) -> dict:
    """Read optional VTube Studio sidecar (<name>.vtube.json) shipped in most VTS models."""
    parent = model_path.parent
    stem = model_path.name[:-len(".model3.json")] if model_path.name.lower().endswith(".model3.json") else model_path.stem
    direct = parent / f"{stem}.vtube.json"
    if direct.is_file():
        return _read_json(direct)
    try:
        for candidate in sorted(parent.glob("*.vtube.json")):
            if candidate.is_file():
                return _read_json(candidate)
    except OSError:
        pass
    return {}


def _motion_file_exists(base_dir: Path, filename: str) -> bool:
    if not filename:
        return False
    clean = Path(filename).name
    for candidate in (
        base_dir / filename,
        base_dir / clean,
        base_dir / "exp" / clean,
        base_dir / "motions" / clean,
        base_dir / "motion" / clean,
    ):
        if candidate.is_file():
            return True
    return False


def build_profile(model_path: str | Path, *, model: dict | None = None) -> ModelProfile:
    """Read one model's own files into a capability profile.

    ``model`` accepts an already-parsed model3.json so callers that had to read
    it anyway (the library inspector) do not pay for a second read.
    """
    path = Path(model_path)
    if model is None:
        model = _read_json(path)
    refs = model.get("FileReferences") if isinstance(model.get("FileReferences"), dict) else {}
    vtube = _load_vtube_sidecar(path)
    profile = ModelProfile(path=str(path))
    notes: list[str] = []

    motions = refs.get("Motions")
    profile.motion_groups = tuple(motions) if isinstance(motions, dict) else ()
    if not profile.motion_groups and vtube:
        vts_refs = vtube.get("FileReferences") if isinstance(vtube.get("FileReferences"), dict) else {}
        idle_anim = str(vts_refs.get("IdleAnimation") or "").strip()
        if idle_anim and _motion_file_exists(path.parent, idle_anim):
            # live2d-py automatically registers standalone .motion3.json files under "Idle".
            profile.motion_groups = ("Idle",)
            notes.append(f"从 .vtube.json 识别原生待机动画：{idle_anim}")
    profile.motion_map = resolve_motion_map(profile.motion_groups)
    if profile.motion_groups and not profile.motion_map:
        notes.append(f"动作组 {list(profile.motion_groups)} 无可用映射")

    expr_entries = [
        e for e in refs.get("Expressions") or []
        if isinstance(e, dict) and isinstance(e.get("Name"), str)
    ]
    expressions = [e["Name"] for e in expr_entries]
    expr_by_file: dict[str, str] = {}
    for entry in expr_entries:
        rel_file = str(entry.get("File") or "").strip()
        if rel_file:
            expr_by_file[rel_file] = entry["Name"]
            expr_by_file[Path(rel_file).name] = entry["Name"]

    profile.expressions = tuple(expressions)
    persistent = [n for n in WATERMARK_EXPRESSIONS if n in expressions]
    for saved_file in vtube.get("SavedActiveExpressions") or []:
        if isinstance(saved_file, str):
            mapped_name = expr_by_file.get(saved_file) or expr_by_file.get(Path(saved_file).name)
            if mapped_name and mapped_name not in persistent:
                persistent.append(mapped_name)
    profile.persistent_expressions = tuple(persistent)

    expr_labels: dict[str, str] = {name: name for name in expressions}
    for hk in vtube.get("Hotkeys") or []:
        if not isinstance(hk, dict):
            continue
        hk_file = str(hk.get("File") or "").strip()
        hk_name = str(hk.get("Name") or "").strip()
        if hk_file and hk_name:
            mapped_name = expr_by_file.get(hk_file) or expr_by_file.get(Path(hk_file).name)
            if mapped_name:
                expr_labels[mapped_name] = f"{mapped_name} {hk_name}"

    display = _read_json(path.parent / refs["DisplayInfo"]) if isinstance(refs.get("DisplayInfo"), str) else {}
    param_names = {p.get("Id"): p.get("Name") or "" for p in display.get("Parameters") or [] if isinstance(p, dict)}
    profile.param_names = param_names
    profile.part_names = {p.get("Id"): p.get("Name") or "" for p in display.get("Parts") or [] if isinstance(p, dict)}
    physics = _read_json(path.parent / refs["Physics"]) if isinstance(refs.get("Physics"), str) else {}

    # Without cdi3 the parameter list is unknown; assume the Cubism standard set.
    known = set(param_names) or set(ANGLE_CHANNELS + EYE_CHANNELS + (MOUTH_CHANNEL,))
    driven = _physics_outputs(physics)
    inputs = _physics_inputs(physics)
    vts_param_map: dict[str, str] = {}
    for pset in vtube.get("ParameterSettings") or []:
        if not isinstance(pset, dict):
            continue
        vts_in = str(pset.get("Input") or "").strip()
        vts_out = str(pset.get("OutputLive2D") or "").strip()
        std_channel = _VTS_INPUT_TO_STANDARD.get(vts_in)
        if std_channel and vts_out and std_channel not in vts_param_map:
            vts_param_map[std_channel] = vts_out

    for channel in ANGLE_CHANNELS + EYE_CHANNELS + (MOUTH_CHANNEL,):
        target_param = channel if channel in known else vts_param_map.get(channel, "")
        if not target_param or target_param not in known:
            continue
        if target_param in driven:
            source = inputs.get(target_param)
            if source and source in known:
                profile.channels[channel] = source
                notes.append(f"{channel} 由物理驱动，改写输入 {source}")
            else:
                notes.append(f"{channel} 由物理驱动且无单一输入，跳过")
            continue
        profile.channels[channel] = target_param

    # Toggle candidates: named, not simulated, not a standard face/pose channel
    # (e.g. "左眼 微笑" must not become "开心"). The pet keeps only 0..1 switches
    # after reading real ranges from the loaded model.
    feeds = {(i.get("Source") or {}).get("Id")
             for s in physics.get("PhysicsSettings") or [] for i in s.get("Input") or []}
    # Unlabeled parameters (display name == id) are rig internals, not switches.
    toggles = {pid: _toggle_name(name) for pid, name in param_names.items()
               if pid not in driven and pid not in feeds and _toggle_name(name)
               and _toggle_name(name) != pid and not pid.startswith(_STANDARD_PREFIXES)}
    for emotion, keywords in EMOTION_KEYWORDS.items():
        expression = _first(keywords, expressions, labels=expr_labels)
        if expression:
            profile.emotions[emotion] = ("expression", expression)
            continue
        toggle = _first(keywords, list(toggles), labels=toggles)
        if toggle:
            profile.emotions[emotion] = ("params", {toggle: 1.0})

    _fill_from_idle(profile.motion_map, keep=_apply_override(profile, path.parent / OVERRIDE_FILE, notes))

    claimed_exprs = {
        target
        for kind, target in profile.emotions.values()
        if kind == "expression" and isinstance(target, str)
    }
    persistent_set = set(profile.persistent_expressions)
    if not profile.toggle_expressions:
        raw_toggles = [
            expr
            for expr in expressions
            if expr not in persistent_set
            and expr not in claimed_exprs
            and (_is_explicit_toggle_name(expr) or not _is_emotion_expression_name(expr))
        ]
        # Place watermark switches at the end so outfits/props appear first in menus.
        raw_toggles.sort(key=lambda item: (1 if "水印" in item else 0))
        profile.toggle_expressions = tuple(raw_toggles)
    toggle_list = list(profile.toggle_expressions)
    profile.working_expression = _first(WORKING_EXPRESSION_KEYWORDS, toggle_list)
    profile.idle_prop_expression = _first(IDLE_PROP_EXPRESSION_KEYWORDS, toggle_list)

    profile.notes = tuple(notes)
    return profile


def _apply_override(profile: ModelProfile, file: Path, notes: list[str]) -> set[str]:
    """User corrections win over guesses. Unknown targets are dropped, not trusted.

    Returns the intents the user handled, so the idle fallback does not quietly
    undo an explicit ``null``.
    """
    handled: set[str] = set()
    data = _read_json(file)
    motions = data.get("motions")
    if isinstance(motions, dict):
        known = set(profile.motion_groups)
        for intent, group in motions.items():
            if intent not in MOTION_INTENTS:
                notes.append(f"忽略未知的动作意图：{intent}")
            elif group is None:
                profile.motion_map.pop(intent, None)
                handled.add(intent)
            elif isinstance(group, str) and group in known:
                profile.motion_map[intent] = group
                handled.add(intent)
            else:
                notes.append(f"忽略无效的动作映射：{intent} → {group}")

    emotions = data.get("emotions")
    if not isinstance(emotions, dict):
        return handled
    for emotion, target in emotions.items():
        if emotion not in EMOTION_KEYWORDS:
            continue
        if target is None:
            profile.emotions.pop(emotion, None)
        elif isinstance(target, str) and target in profile.expressions:
            profile.emotions[emotion] = ("expression", target)
        elif isinstance(target, dict) and target and all(
                isinstance(k, str) and isinstance(v, (int, float)) for k, v in target.items()):
            profile.emotions[emotion] = ("params", {k: float(v) for k, v in target.items()})
        else:
            notes.append(f"忽略无效的情绪配置：{emotion}")
    return handled


def profile_template(profile: ModelProfile) -> dict:
    """Editable starting point for a model whose automatic detection is wrong.

    Seeded from what the files already say, so the user only fixes the parts the
    pet got wrong instead of writing a profile from scratch. Every key is
    optional: an empty file is the same as no file.
    """
    return {
        "motions": dict(profile.motion_map),
        "emotions": {name: target if kind == "expression" else dict(target)
                     for name, (kind, target) in profile.emotions.items()},
    }
