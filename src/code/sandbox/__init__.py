"""第10课沙盒能力的可复用实现。

模块对应关系：
- filters.py      §4 三代名单过滤器（教学 / 对抗样本）
- preprocess.py   §8 围栏提取、归一化、指纹
- checker.py      §8 生产形态 AST 白名单 + 二次编译
- docker_runner.py §6/§9 Docker 边界与执行
- runner.py       §9 容器内执行器
- accept.py       §10 五要件验收
"""

from .accept import accept
from .checker import Hit, Report, check_and_compile, check_ast_whitelist, parse_candidate
from .docker_runner import DEFAULT_IMAGE, build_argv, docker_info, run_in_sandbox
from .filters import check_ast_blacklist, check_string_blacklist, check_wl_compact
from .preprocess import clean_source, fingerprint

__all__ = [
    "Hit",
    "Report",
    "accept",
    "build_argv",
    "check_and_compile",
    "check_ast_blacklist",
    "check_ast_whitelist",
    "check_string_blacklist",
    "check_wl_compact",
    "clean_source",
    "docker_info",
    "DEFAULT_IMAGE",
    "fingerprint",
    "parse_candidate",
    "run_in_sandbox",
]
