"""
@author axiner
@version v0.1.0
@created 2026/12/26 12:26
@abstract logging
@description
@history
"""

from contextvars import ContextVar

from toollib.log import init_logger as _init_logger

from aimocker.config import log_dir, settings

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")
client_ip_var: ContextVar[str] = ContextVar("client_ip", default="-")

_FMT = "%(asctime)s %(levelname)s %(request_id)s %(client_ip)s %(name)s %(filename)s:%(lineno)d %(message)s"


def init_logger(
    level: str = "INFO",
    serialize: bool = False,
    enable_console: bool = True,
    enable_file: bool = True,
):
    """初始化日志器，输出到当前端口目录下的 logs，返回标准库 Logger。"""
    return _init_logger(
        level=level,
        context_vars={"request_id": request_id_var, "client_ip": client_ip_var},
        fmt=_FMT,
        serialize=serialize,
        enable_console=enable_console,
        enable_file=enable_file,
        outdir=log_dir(),
    )


logger = init_logger(level=settings.log_level.upper())
