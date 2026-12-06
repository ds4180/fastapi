"""
============================================================================
[태스크 워커 도메인 핸들러 등록 패키지 (domain/system/task_handlers/__init__.py)]
============================================================================
"""

from domain.system.task_handlers.media_handlers import register_media_handlers
from domain.system.task_handlers.system_handlers import register_system_handlers


def register_builtin_handlers(register_handler) -> None:
    register_system_handlers(register_handler)
    register_media_handlers(register_handler)
