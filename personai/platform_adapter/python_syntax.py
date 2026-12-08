"""Compile the exact source bytes in a short-lived, isolated Python parser."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
import sys

from personai.common.redaction import redact_text


# A malformed or excessively deep source file must not bring down the Host.
# Source is data on stdin. Only this fixed program runs in the child.
_WORKER = """
import json, sys
try:
    compile(sys.stdin.buffer.read(), '<edited file>', 'exec', dont_inherit=True)
except SyntaxError as exc:
    result = ['error', exc.lineno, exc.msg[:320]]
except (RecursionError, MemoryError, OverflowError):
    result = ['unavailable', None, 'Compiler resource limit']
else:
    result = ['passed', None, '']
print(json.dumps(result, ensure_ascii=True))
"""


@dataclass(frozen=True)
class SyntaxCheck:
    status: str
    line: int | None = None
    message: str = ''

    def feedback(self) -> str:
        if self.status == 'passed':
            return 'Python 语法通过。'
        if self.status == 'unavailable':
            return f'文件已写入，Python 语法检查未完成（{self.message}）。'
        location = f'第 {self.line} 行：' if self.line else ''
        return f'文件已写入，Python 语法检查失败。{location}{self.message}'


def check_python(path: Path, data: bytes) -> SyntaxCheck | None:
    if path.suffix.lower() != '.py':
        return None
    try:
        executable = Path(sys.executable)
        if getattr(sys, 'frozen', False):
            from personai.plugins.bundled_runtime import bundled_runtime_dir, check_bundled
            runtime = bundled_runtime_dir()
            if runtime is None or check_bundled(runtime):
                return SyntaxCheck('unavailable', message='便携 Python 运行时不可用')
            executable = runtime / 'python.exe'
        result = subprocess.run(
            [str(executable), '-I', '-S', '-B', '-Wignore', '-c', _WORKER],
            cwd=executable.parent, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=5, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=True,
        )
        status, line, reason = json.loads(result.stdout)
    except subprocess.TimeoutExpired:
        return SyntaxCheck('unavailable', message='检查超时')
    except (OSError, subprocess.CalledProcessError, ValueError):
        return SyntaxCheck('unavailable', message='编译器未返回结果')
    if status == 'unavailable':
        return SyntaxCheck(status, message='编译器资源不足')
    message = '缺少冒号（:）' if reason == "expected ':'" else redact_text(reason, limit=320)
    return SyntaxCheck(status, line if line and line > 0 else None, message)
