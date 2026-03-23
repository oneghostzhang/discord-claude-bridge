"""
共用 logger 設定。
在 main.py 最早期呼叫 setup_logging()，之後各模組用 get_logger(__name__) 取得 logger。
"""

import logging
import os
import time
from logging.handlers import RotatingFileHandler

LOG_DIR = os.path.join(os.path.dirname(__file__), "logs")

_FMT = "[%(asctime)s][%(name)s] %(message)s"
_DATE_FMT = "%H:%M:%S"


def setup_logging(level: int = logging.DEBUG) -> None:
    os.makedirs(LOG_DIR, exist_ok=True)

    root = logging.getLogger()
    root.setLevel(level)

    # 避免重複加 handler（uvicorn 重用 root logger 時會觸發）
    if root.handlers:
        return

    fmt = logging.Formatter(_FMT, datefmt=_DATE_FMT)

    # 控制台：INFO 以上
    console = logging.StreamHandler()
    console.setLevel(logging.INFO)
    console.setFormatter(fmt)
    root.addHandler(console)

    # 檔案：每次啟動用時間戳記命名，超過 5 MB 自動 rotate
    timestamp = time.strftime("%Y-%m-%d_%H-%M-%S")
    log_file = os.path.join(LOG_DIR, f"bot_{timestamp}.log")
    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
