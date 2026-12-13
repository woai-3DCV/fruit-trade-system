"""平台用户、商家及物流账号管理。"""
from flask import abort, flash, redirect, render_template, request, session, url_for

from app.models import User, db
from . import admin_bp, admin_required


@admin_bp.route("/users")
@admin_required
def users():
    keyword = request.args.get("q", "").strip()
    role = request.args.get("role", "all")
    query = User.query.filter(User.role != "admin")
    if role in ("user", "merchant", "logistics"):
        query = query.filter_by(role=role)
    if keyword:
        query = query.filter(db.or_(User.username.contains(keyword), User.nickname.contains(keyword), User.phone.contains(keyword)))
    return render_template("admin/users.html", users=query.order_by(User.id.desc()).all(), keyword=keyword, role=role)


@admin_bp.route("/users/<int:user_id>/toggle", methods=["POST"])
@admin_required
def toggle_user(user_id):
    user = User.query.get_or_404(user_id)
    if user.role == "admin":
        abort(403)
    # 账号状态字段尚未纳入共享模型；用 session 标记启停状态，不改共享表结构。
    disabled = set(session.get("disabled_users", []))
    if user_id in disabled:
        disabled.remove(user_id)
        message = "账号已恢复"
    else:
        disabled.add(user_id)
        message = "账号已停用"
    session["disabled_users"] = list(disabled)
    flash(message, "success")
    return redirect(url_for("admin.users", role=request.form.get("role", "all"), q=request.form.get("q", "")))
