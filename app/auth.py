"""认证模块 —— 注册、登录、退出（组长负责，共享）。"""
from flask import Blueprint, render_template, request, redirect, url_for, session, flash
from werkzeug.security import generate_password_hash, check_password_hash
import re

from app.models import db, User, MerchantQualification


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

_PHONE_RE = re.compile(r"^1\d{10}$")


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    """注册：普通用户直接开通；商家注册后进入资质审核流程。"""
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        role = request.form.get("role", "user")
        phone = request.form.get("phone", "").strip()
        nickname = request.form.get("nickname", "").strip()

        if not username or len(username) < 3:
            flash("用户名至少 3 个字符", "error")
            return redirect(url_for("auth.register"))
        if len(password) < 6:
            flash("密码至少 6 位", "error")
            return redirect(url_for("auth.register"))
        if role not in ("user", "merchant"):
            flash("只能注册普通用户或商家身份", "error")
            return redirect(url_for("auth.register"))
        if phone and not _PHONE_RE.match(phone):
            flash("手机号格式不正确（应为 11 位、1 开头）", "error")
            return redirect(url_for("auth.register"))
        if User.query.filter_by(username=username).first():
            flash("该用户名已被注册", "error")
            return redirect(url_for("auth.register"))

        user = User(
            username=username,
            password_hash=generate_password_hash(password),
            role=role,
            phone=phone or None,
            nickname=nickname or username,
        )
        db.session.add(user)
        db.session.flush()  # 拿到 user.id

        if role == "merchant":
            # 商家注册：创建资质审核记录，待管理员审核通过后才能上架商品
            license_no = request.form.get("license_no", "").strip()
            db.session.add(MerchantQualification(
                merchant_id=user.id,
                license_no=license_no or None,
                status="待审核",
            ))
            db.session.commit()
            flash("注册成功！商家资质已提交审核，请等待平台管理员审核通过后再上架商品", "success")
        else:
            db.session.commit()
            flash("注册成功，请登录", "success")

        return redirect(url_for("auth.login"))

    return render_template("register.html")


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
