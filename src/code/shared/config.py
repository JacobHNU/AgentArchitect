"""运行配置。

目的：两个项目共用同一份 .env、模型端点和业务契约配置。
功能：
- 从当前目录向上查找 .env 并加载
- 初始化 Agently 的 OpenAICompatible 设置
- 加载 config/job_posting.yaml，并与 JobPosting 做漂移检查
使用方式：
    import src.code.shared.config  # 导入即完成初始化

    from src.code.shared.config import MODEL, ROLE, RULES
"""

import os
import sys
from pathlib import Path

from agently import Agently
from dotenv import load_dotenv

from .contract import JobPosting

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contract_config import ContractConfig  # noqa: E402  （需要先把 ROOT 放进 sys.path）

ENV_PATH = next(
    (base / ".env" for base in (Path.cwd(), *Path.cwd().parents) if (base / ".env").exists()),
    ROOT / ".env",
)
load_dotenv(ENV_PATH, override=True)

PROVIDER = os.getenv("AGENT_PROVIDER", "openai").strip().lower()
API_KEY = os.getenv(f"{PROVIDER.upper()}_API_KEY", "").strip()
BASE_URL = (
    os.getenv("AGENT_BASE_URL") or os.getenv(f"{PROVIDER.upper()}_BASE_URL") or ""
).strip() or None
MODEL = (os.getenv("AGENT_MODEL") or os.getenv(f"{PROVIDER.upper()}_MODEL") or "").strip()

if not API_KEY:
    raise RuntimeError(f"未找到 API Key，请检查 {ENV_PATH}")
if not MODEL:
    raise RuntimeError("未设置模型名，请检查 AGENT_MODEL")

Agently.set_settings(
    "OpenAICompatible",
    {
        "base_url": BASE_URL,
        "api_key": API_KEY,
        "model": MODEL,
    },
)

CONFIG = ContractConfig.load(ROOT / "config/job_posting.yaml")
CONFIG.assert_matches(JobPosting)

ROLE = CONFIG.role
RULES = CONFIG.rules_text
