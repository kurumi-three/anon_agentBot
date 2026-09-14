"""真实场景验证：task_execution vs discussion。

手动跑，对比两种模式的行为差异。
"""
from personai import task_execution
from personai.discussion import DiscussionEvents
from personai import members as members_store
import time


def demo_task_execution():
    """演示：顺序任务执行，帮手完整处理不受短轮约束。"""
    print("=== Task Execution Mode ===\n")

    # 模拟帮手列表（从 .personai/discussion-members.json 读）
    all_members = members_store.list_members()
    if len(all_members) < 2:
        print("需要至少 2 个帮手才能演示，请先配置 .personai/discussion-members.json")
        return

    participants = all_members[:3]  # 取前 3 个
    print(f"参与帮手：{[m['name'] for m in participants]}\n")

    # 事件回调
    def on_moderator(text):
        print(f"[协调器] {text}\n")

    def on_speaker_start(member_id, name):
        print(f"[{name} 开始任务]")

    def on_delta(member_id, text):
        print(text, end="", flush=True)

    def on_speaker_done(member_id, full_text):
        print(f"\n[{member_id} 任务完成]\n")

    def on_summary(text):
        print(f"\n=== 最终汇总 ===\n{text}\n")

    def on_error(msg):
        print(f"\n[错误] {msg}\n")

    def on_finished():
        print("\n=== 执行结束 ===\n")

    events = DiscussionEvents(
        on_moderator=on_moderator,
        on_speaker_start=on_speaker_start,
        on_delta=on_delta,
        on_speaker_done=on_speaker_done,
        on_summary=on_summary,
        on_error=on_error,
        on_finished=on_finished,
    )

    # 启动
    topic = "f(x)=x²-3 的极值是多少？"
    print(f"问题：{topic}\n")

    ctx = task_execution.run_task_execution(
        topic=topic,
        participants=participants,
        events=events,
    )

    # 等待完成
    for _ in range(600):  # 最多等 60 秒
        time.sleep(0.1)
        if hasattr(ctx, '_task_results'):
            # 后台线程还在跑，检查 on_finished 是否被调
            pass

    print("演示结束。观察：")
    print("1. 每个帮手是否完整执行任务（不是 2-4 句就停）")
    print("2. 没有协调器反复判断「下一个该谁说话」")
    print("3. 任务按顺序执行：A 完成 → B 开始 → B 完成 → C 开始")


if __name__ == "__main__":
    demo_task_execution()
