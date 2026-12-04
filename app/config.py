from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("GOVACATION_DATA_DIR", str(BASE_DIR / "data")))
DB_PATH = Path(os.environ.get("GOVACATION_DB_PATH", str(DATA_DIR / "govacation.db")))

APP_NAME = "GoVacation"
APP_VERSION = "1.0.0"

# 固定系统管理员账号与初始密码（入库时使用 PBKDF2-SHA256 加盐加密存储）
ADMIN_USERNAME = "admin"
ADMIN_INITIAL_PASSWORD = os.environ.get("GOVACATION_ADMIN_PASSWORD", "demon5254")
DEFAULT_USER_INITIAL_PASSWORD = "123456"

# 会话与安全配置
SESSION_COOKIE_NAME = "gv_session"
SESSION_EXPIRE_DAYS = 30
LOGIN_MAX_ATTEMPTS = 8
LOGIN_WINDOW_SECONDS = 300

# 预设低饱和度色板（克制简洁）
PRESET_COLORS = [
    {"hex": "#2563EB", "name": "钴蓝"},
    {"hex": "#0D9488", "name": "青碧"},
    {"hex": "#4F46E5", "name": "靛蓝"},
    {"hex": "#D97706", "name": "琥珀"},
    {"hex": "#059669", "name": "松绿"},
    {"hex": "#DC2626", "name": "绛红"},
    {"hex": "#7C3AED", "name": "紫藤"},
    {"hex": "#64748B", "name": "岩灰"},
]
