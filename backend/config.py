"""全局配置：路径、常量。

所有运行时数据存放在项目根目录的 data/ 下：
- data/sql_audit.db   SQLite 数据库（项目、SQL 条目、分析记录、连接配置）
- data/exports/       导出的 HTML / Markdown 报告
"""
from pathlib import Path

# 项目根目录（backend/ 的上一级）
BASE_DIR = Path(__file__).resolve().parent.parent

# 前端静态文件目录
FRONTEND_DIR = BASE_DIR / "frontend"

# 数据目录
DATA_DIR = BASE_DIR / "data"
EXPORT_DIR = DATA_DIR / "exports"
DB_PATH = DATA_DIR / "sql_audit.db"

# 服务配置
HOST = "127.0.0.1"
PORT = 8000

# 批量分析并发上限（同时打开的数据库连接数）
BATCH_CONCURRENCY = 4

# 数据库探测超时（秒 / 毫秒）
DB_CONNECT_TIMEOUT = 10
PROBE_READ_TIMEOUT_MS = 30000

# 扫描时跳过的目录名
SKIP_DIRS = {"target", "build", ".git", "node_modules", "out", "dist", ".idea"}

# 拖拽文件夹解析：浏览器安全限制拿不到拖入文件夹的本机绝对路径，只能拿到名称。
# 后端遍历用户主目录建立「文件夹名 → 绝对路径」索引后按名称反查。
FOLDER_INDEX_DEPTH = 4          # 主目录下最大遍历深度
FOLDER_INDEX_TTL_SECONDS = 300  # 索引缓存有效期（秒），过期后重建
# 排除的目录名（不区分大小写）：系统大目录与构建产物，避免无效遍历
FOLDER_INDEX_EXCLUDES = {
    "library", "applications", "movies", "music", "pictures", "public", "trash",
    "go", "venv", "__pycache__",
} | SKIP_DIRS
# 除主目录外额外索引的根（不存在则忽略；/Volumes 覆盖外接磁盘）
FOLDER_INDEX_EXTRA_ROOTS = ["/Volumes", "/opt", "/srv", "/data"]

# 支持的源码扩展名
JAVA_EXT = ".java"
XML_EXT = ".xml"


def ensure_dirs() -> None:
    """确保运行时目录存在。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
