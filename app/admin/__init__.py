"""平台管理端蓝图与模块注册。"""
from functools import wraps

from flask import Blueprint, flash, redirect, url_for
from app.auth import activate_role_session

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if activate_role_session("admin") is None:
            flash("管理员登录状态已失效，请登录管理员账号", "error")
            return redirect(url_for("auth.login"))
        return view(*args, **kwargs)
    return wrapped


# 导入各页面模块时，装饰器会把路由注册到同一个蓝图上。
from . import overview, qualifications, users, complaints  # noqa: E402,F401
