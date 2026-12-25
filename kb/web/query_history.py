"""兼容旧 Web 导入路径；通用历史实现位于 kb.history。"""
from kb.history import HistoryUnavailable, MongoHistoryStore

__all__ = ["HistoryUnavailable", "MongoHistoryStore"]
