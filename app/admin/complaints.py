"""平台投诉查询与处理。"""

from flask import flash, redirect, render_template, request, url_for

from app.models import Complaint, User, db
from . import admin_bp, admin_required
from .services import complaint_summary


@admin_bp.route("/complaints")
@admin_required
def complaints():
    keyword = request.args.get("q", "").strip()
    status = request.args.get("status", "全部")
    query = Complaint.query
    if status in ("待处理", "已处理"):
        query = query.filter_by(status=status)
    if keyword:
        query = query.filter(Complaint.content.contains(keyword))
    rows = query.order_by(Complaint.id.desc()).all()
    complainants = {u.id: u for u in User.query.filter(
        User.id.in_([c.user_id for c in rows if c.user_id])
    ).all()} if rows else {}
    complaint_summaries = {c.id: complaint_summary(c.content) for c in rows}
    return render_template("admin/complaints.html", complaints=rows,
                           complainants=complainants, keyword=keyword, status=status,
                           complaint_summaries=complaint_summaries)


@admin_bp.route("/complaints/<int:complaint_id>/resolve", methods=["POST"])
@admin_required
def resolve_complaint(complaint_id):
    complaint = Complaint.query.get_or_404(complaint_id)
    result = (request.form.get("resolution") or "").strip()
    note = (request.form.get("resolution_note") or "").strip()
    allowed = {"投诉不成立", "协调退款", "协调补偿", "对商家处罚", "对用户处罚", "其他处理"}
    if result not in allowed or not note:
        flash("请选择处理结果并填写处理说明", "error")
        return redirect(url_for("admin.complaints"))
    complaint.status = "已处理"
    complaint.content = f"{complaint.content}【平台处理】{result}：{note[:300]}"
    db.session.commit()
    flash("投诉处理结果已保存", "success")
    return redirect(request.referrer or url_for("admin.complaints"))
