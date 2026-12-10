"""认证模块 —— 注册、登录、退出（组长负责，共享）。"""
from flask import Blueprint, render_template, request, redirect, url_for, session, flash
from werkzeug.security import generate_password_hash, check_password_hash

from app.models import db, User


def activate_role_session(role):
    """切换当前请求使用的身份，同时保留同一浏览器内已登录的其他身份。"""
    identities = dict(session.get("role_identities", {}))
    identity = identities.get(role)

    # 兼容旧版单身份会话，并在切换身份前把当前登录者保留下来。
    if not identity and session.get("role") == role and session.get("user_id") is not None:
        identity = {
            "user_id": session.get("user_id"),
            "username": session.get("username", ""),
            "nickname": session.get("nickname", ""),
        }
        identities[role] = identity
        session["role_identities"] = identities

    if not identity:
        return None

    session["user_id"] = identity["user_id"]
    session["username"] = identity.get("username", "")
    session["nickname"] = identity.get("nickname", "")
    session["role"] = role
    return identity["user_id"]

auth_bp = Blueprint("auth", __name__)


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        role = request.form.get("role", "")

        user = User.query.filter_by(username=username).first()
        if user is None or not check_password_hash(user.password_hash, password):
            flash("用户名或密码错误", "error")
            return redirect(url_for("auth.login"))

        if user.role != role:
            flash("该账号的身份与所选身份不符", "error")
            return redirect(url_for("auth.login"))

        # 同一浏览器可分别登录用户、商家和管理员；各端请求时激活自己的身份。
        identities = dict(session.get("role_identities", {}))
        if session.get("role") and session.get("user_id") is not None:
            identities.setdefault(session["role"], {
                "user_id": session["user_id"],
                "username": session.get("username", ""),
                "nickname": session.get("nickname", ""),
            })
        identities[user.role] = {
            "user_id": user.id,
            "username": user.username,
            "nickname": user.nickname or user.username,
        }
        session["role_identities"] = identities
        activate_role_session(user.role)

        # 根据身份跳转到对应端
        role_index = {
            "user": "user.home",
            "merchant": "merchant.home",
            "admin": "admin.home",
            "logistics": "logistics.home",
        }
        return redirect(url_for(role_index.get(user.role, "user.home")))

    return render_template("login.html")


@auth_bp.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))
