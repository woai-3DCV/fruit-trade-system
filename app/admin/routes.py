"""管理端蓝图兼容入口；具体页面路由拆分在同目录各模块中。"""
from app.admin import admin_bp

__all__ = ["admin_bp"]
