"""自改代码(路线 C):worktree 沙箱 + 外部编码 CLI + 人工审查后应用。

- propose_code_change: 在隔离 worktree 里让编码 CLI 干活,产出待审 patch
- apply_change / reject_change: 用户批准或拒绝(模型不可调用)
- 终端审查入口: python -m personai.selfedit [list|show|apply|reject]
"""
from .service import apply_change, propose_code_change, reject_change
from .store import list_records, load_record

__all__ = [
    "propose_code_change",
    "apply_change",
    "reject_change",
    "list_records",
    "load_record",
]
