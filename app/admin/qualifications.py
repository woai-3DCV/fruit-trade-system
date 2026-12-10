"""商家资质审核页面及操作。"""
from flask import abort, flash, redirect, render_template, request, url_for

from app.models import MerchantQualification, User, db
from . import admin_bp, admin_required


@admin_bp.route("/qualifications")
@admin_required
def qualifications():
    status = request.args.get("status", "全部")
    keyword = request.args.get("q", "").strip()
    query = MerchantQualification.query
    if status in ("待审核", "通过", "驳回"):
        query = query.filter_by(status=status)
    rows = query.order_by(MerchantQualification.id.desc()).all()
    merchants = {u.id: u for u in User.query.filter(
        User.id.in_([r.merchant_id for r in rows])
    ).all()} if rows else {}
    if keyword:
        needle = keyword.lower()
        rows = [r for r in rows if
                needle in ((merchants[r.merchant_id].username or "").lower() if r.merchant_id in merchants else "") or
                needle in ((merchants[r.merchant_id].nickname or "").lower() if r.merchant_id in merchants else "") or
                needle in (r.license_no or "").lower()]
    return render_template("admin/qualifications.html", qualifications=rows,
                           merchants=merchants, status=status, keyword=keyword)


@admin_bp.route("/qualification/<int:item_id>", methods=["POST"])
@admin_required
def review_qualification(item_id):
    item = MerchantQualification.query.get_or_404(item_id)
    decision = request.form.get("decision")
    if decision not in ("通过", "驳回"):
        abort(400)
    item.status = decision
    db.session.commit()
    flash(f"商家资质已{decision}", "success")
    return redirect(request.referrer or url_for("admin.qualifications"))
