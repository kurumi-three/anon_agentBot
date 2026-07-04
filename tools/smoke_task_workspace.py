# -*- coding: utf-8 -*-
"""任务卡工作区端到端离屏冒烟(不发网络,stub 引擎)。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication

app = QApplication([])

from unittest.mock import patch

from personai import workspace_tasks
from personai.workspace_manager import WorkspaceManager

M1 = {"id": "m1", "name": "架构师", "tint": "#8cb4ff", "persona": "关注架构"}
M2 = {"id": "m2", "name": "质疑者", "tint": "#f4a6c0", "persona": "挑毛病"}

mgr = WorkspaceManager()

# 1. 生成两只宠 + 一张卡
p1 = mgr.spawn_pet(M1)
p2 = mgr.spawn_pet(M2)
assert p1 is not None and p2 is not None
card = mgr.create_task_card("评估重构方案", "范围:登录模块")
tid = card.task_id
assert mgr.has_card(tid)
assert len(workspace_tasks.list_tasks()) == 1
print("1. 生成宠+卡 OK")

# 2. 连线释放命中卡:先卡后宠的判定顺序
center = card.frameGeometry().center()
mgr._on_link_start(p1, p1.connector_point())
mgr._on_link_release(p1, center)
assert mgr.task_links == {tid: ["m1"]}, mgr.task_links
# 去重
mgr._on_link_start(p1, p1.connector_point())
mgr._on_link_release(p1, center)
assert mgr.task_links[tid] == ["m1"]
assert card.linked_pill.text() == "已连 1 只"
print("2. 连线挂载+去重 OK")

# 3. 单宠执行:stub stream_chat,同步吐两个 delta 后返回
def fake_stream(messages, mode="default", *, config=None, on_delta=None, should_stop=None, **kw):
    assert "架构师" in messages[0]["content"]          # persona 进了 system
    assert "评估重构方案" in messages[1]["content"]     # 任务进了 user
    for d in ("方案", "可行"):
        if on_delta:
            on_delta(d)
    return "方案可行"

with patch("personai.workspace_manager.stream_chat", side_effect=fake_stream), patch(
    "personai.workspace_manager.resolve_model_config_by_id", return_value=None
):
    mgr._start_task(tid)
    # 桥线程极快,等它跑完 + 信号排队送达
    import time
    for _ in range(100):
        app.processEvents()
        if card._status == "done":
            break
        time.sleep(0.02)
assert card._status == "done", card._status
assert card._result == "方案可行"
on_disk = workspace_tasks.list_tasks()[0]
assert on_disk["status"] == "done" and on_disk["result"] == "方案可行"
assert not mgr._task_bridges  # 桥已清
print("3. 单宠执行→结果落卡落盘 OK")

# 4. 多宠讨论:再挂一只,stub run_discussion 立即回调 summary
mgr.attach_pet_to_task("m2", tid)
assert mgr.task_links[tid] == ["m1", "m2"]

class FakeHandle:
    def cancel(self):
        pass

captured = {}
def fake_run_discussion(topic, participants, events, **kw):
    captured["topic"] = topic
    captured["names"] = [p["name"] for p in participants]
    events.on_speaker_start("m1", "架构师")
    events.on_delta("m1", "我认为…")
    events.on_speaker_done("m1", "我认为…")
    events.on_summary("共识:分两步走")
    events.on_finished()
    return FakeHandle()

card.set_status("pending")  # 重置为可开始
with patch("personai.workspace_manager.discussion_engine.run_discussion", side_effect=fake_run_discussion):
    mgr._start_task(tid)
    for _ in range(100):
        app.processEvents()
        if card._status == "done" and card._result == "共识:分两步走":
            break
assert "评估重构方案" in captured["topic"] and captured["names"] == ["架构师", "质疑者"]
assert card._result == "共识:分两步走", card._result
print("4. 多宠讨论→summary 落卡 OK")

# 5. 收起一只宠:从任务链接摘除,卡计数更新
mgr.remove_pet(p2)
assert mgr.task_links[tid] == ["m1"]
assert card.linked_pill.text() == "已连 1 只"
print("5. 收宠摘链接 OK")

# 6. 恢复幂等:restore 两次不重复
mgr.restore_task_cards()
mgr.restore_task_cards()
assert len(mgr._cards) == 1
print("6. 恢复幂等 OK")

# 7. 删卡:存储同步删除
mgr._remove_card(card)
assert not mgr.has_card(tid) and workspace_tasks.list_tasks() == []
print("7. 删卡清存储 OK")

mgr.shutdown()
print("ALL PASS")
