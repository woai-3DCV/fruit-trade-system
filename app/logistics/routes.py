"""物流端路由（D 负责）。

模块：配送任务、物流追踪，以及创新点：冷链温控追踪、运输异常预警。
严格遵循《物流端开发与UML大作业实施指南_V2》：
  - 只改 app/logistics，其它目录只 import 读取；
  - 不新增数据库表，只用 Logistics / TemperatureLog，Order / User 只读核对；
  - 物流端不创建 Logistics 记录（由商家端外部生成），只查询与更新；
  - 页面全部用 render_template_string 内联渲染，不动 templates；
  - 状态只允许 待发货→运输中→已完成，后端逐次校验；
  - 所有写库操作统一 try/commit/rollback 事务处理。

路由清单（与 V2 3.5 一致）：
  GET  /logistics/                              home()
  GET  /logistics/task/<int:logistics_id>       task_detail()
  POST /logistics/task/<int:logistics_id>/start start_shipping()
  POST /logistics/task/<int:logistics_id>/update update_location()
  POST /logistics/task/<int:logistics_id>/temperature add_temperature()
  POST /logistics/task/<int:logistics_id>/complete  complete_delivery()
  GET  /logistics/track                         track()
  GET  /logistics/temperature                   temperature()
"""
from datetime import datetime
from functools import wraps

from flask import Blueprint, abort, flash, redirect, request, session, url_for

from app.models import TemperatureLog, db
from app.logistics import rules, services, views

logistics_bp = Blueprint("logistics", __name__, url_prefix="/logistics")


# ============================================================
# 角色校验（V2 5.1）：GET / POST 全部加装饰器，防止越权调用
# ============================================================
def logistics_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            flash("请先登录", "error")
            return redirect(url_for("auth.login"))
        if session.get("role") != "logistics":
            abort(403)
        return view(*args, **kwargs)

    return wrapped


# ============================================================
# 内部辅助：取任务/订单，统一 404 与回跳
# ============================================================
def _task_or_404(logistics_id):
    task = services.get_task(logistics_id)
    if task is None:
        abort(404)
    return task


def _order_of(task):
    order = services.get_order(task.order_id)
    if order is None:
        abort(404)
    return order


def _back_to_detail(task):
    return redirect(url_for("logistics.task_detail", logistics_id=task.id))


def _reject(task, message):
    """统一拒绝出口：提示 + 回详情页，数据保持不变。"""
    flash(message, "error")
    return _back_to_detail(task)


# ============================================================
# LF-01 配送任务列表
# ============================================================
@logistics_bp.route("/")
@logistics_required
def home():
    """Logistics join Order 列表；空数据展示"暂无配送任务"（V2 5.2）。"""
    status_filter = (request.args.get("status") or "").strip()
    keyword = (request.args.get("kw") or "").strip()

    tasks = services.task_rows(status=status_filter, keyword=keyword)
    return views.render_page(
        "配送任务",
        views.HOME_BODY,
        active="home",
        tasks=tasks,
        counts=services.status_counts(),
        status_options=rules.STATUS_VALUES,
        status_filter=status_filter if status_filter in rules.STATUS_VALUES else "",
        keyword=keyword,
    )


# ============================================================
# LF-02 / LF-07 任务详情：订单信息、温度历史、实时预警
# ============================================================
@logistics_bp.route("/task/<int:logistics_id>")
@logistics_required
def task_detail(logistics_id):
    task = _task_or_404(logistics_id)
    order = _order_of(task)
    row = services.task_row(task, order)

    logs = services.temperature_log_rows(task.id)
    latest = services.latest_temperature(task.id)
    # V2 3.3：预警按最近一条 TemperatureLog 实时计算，不写入任何表
    alert = rules.evaluate_temperature(latest.temperature) if latest else None

    return views.render_page(
        f"任务详情 #{task.id}",
        views.DETAIL_BODY,
        active="home",
        task=row,
        logs=logs,
        latest=latest,
        alert=alert,
    )


# ============================================================
# LF-03 接单：待发货 → 运输中（只改 Logistics.status）
# ============================================================
@logistics_bp.route("/task/<int:logistics_id>/start", methods=["POST"])
@logistics_required
def start_shipping(logistics_id):
    task = _task_or_404(logistics_id)

    # 接单动作的目标状态只能是"运输中"，不接受前端传别的状态（防越权跳变）
    target = (request.form.get("status") or rules.STATUS_SHIPPING).strip()
    if target != rules.STATUS_SHIPPING:
        return _reject(task, "接单操作只允许将配送状态置为「运输中」")

    # V2 3.2：后端强制校验，禁止 已完成→运输中 等逆向/跳变
    if not rules.can_transition(task.status, target):
        return _reject(task, f"当前状态为「{task.status}」，不允许执行接单操作")

    try:
        task.status = target
        # 默认不同步 Order.status：写入需组长确认后启用
        # 【需组长确认后启用】order.status = "运输中"
        db.session.commit()
    except Exception:
        db.session.rollback()
        return _reject(task, "保存失败，请稍后重试")

    flash("接单成功，配送状态已更新为「运输中」", "success")
    return _back_to_detail(task)


# ============================================================
# LF-04 更新配送员与当前位置（已完成任务只读）
# ============================================================
@logistics_bp.route("/task/<int:logistics_id>/update", methods=["POST"])
@logistics_required
def update_location(logistics_id):
    task = _task_or_404(logistics_id)

    if rules.is_readonly(task.status):
        return _reject(task, "任务已完成，页面只读，不允许继续更新配送信息")

    courier, error = rules.parse_required_text(
        request.form.get("courier"), "配送员", rules.COURIER_MAX_LEN
    )
    if error:
        return _reject(task, error)

    location, error = rules.parse_required_text(
        request.form.get("current_location"), "当前位置", rules.LOCATION_MAX_LEN
    )
    if error:
        return _reject(task, error)

    try:
        # 位置只覆盖最新值，不新增轨迹表（V2 3.4 限制）
        task.courier = courier
        task.current_location = location
        db.session.commit()
    except Exception:
        db.session.rollback()
        return _reject(task, "保存失败，请稍后重试")

    flash(f"配送信息已更新：{courier} / {location}", "success")
    return _back_to_detail(task)


# ============================================================
# LF-05 / LF-06 录入冷链温度 + 实时预警（预警不落库）
# ============================================================
@logistics_bp.route("/task/<int:logistics_id>/temperature", methods=["POST"])
@logistics_required
def add_temperature(logistics_id):
    task = _task_or_404(logistics_id)

    if rules.is_readonly(task.status):
        return _reject(task, "任务已完成，页面只读，不允许继续录入温度")

    # 第一层：录入有效性保护 -30~50℃
    value, error = rules.parse_temperature(request.form.get("temperature"))
    if error:
        return _reject(task, error)

    try:
        db.session.add(TemperatureLog(logistics_id=task.id, temperature=value))
        db.session.commit()
    except Exception:
        db.session.rollback()
        return _reject(task, "保存失败，请稍后重试")

    # 第二层：业务预警 0~8℃，只做页面实时提示，不写入数据库（V2 3.3）
    alert = rules.evaluate_temperature(value)
    if alert:
        flash(alert["message"], "error")
    else:
        flash(f"温度记录已保存（{value}℃），冷链状态正常", "success")
    return _back_to_detail(task)


# ============================================================
# LF-08 完成配送：运输中 → 已完成（仅改 Logistics.status）
# ============================================================
@logistics_bp.route("/task/<int:logistics_id>/complete", methods=["POST"])
@logistics_required
def complete_delivery(logistics_id):
    task = _task_or_404(logistics_id)

    # V2 3.2：只允许 运输中→已完成；待发货→已完成、已完成→已完成 一律拒绝
    if not rules.can_transition(task.status, rules.STATUS_FINISHED):
        return _reject(task, f"当前状态为「{task.status}」，不允许直接完成配送")

    try:
        task.status = rules.STATUS_FINISHED
        # 【组长确认启用】配送完成时同步订单状态为「已完成」，
        # 使物流端、商家端、用户端三端状态一致（否则用户端订单会一直停在「运输中」）。
        # 用户端「确认收货」仍保留，作为用户手动确认的兜底（已完成后幂等，不重复累加销量）。
        order = services.get_order(task.order_id)
        if order is not None and order.status != "已完成":
            order.status = "已完成"
            if order.completed_at is None:
                order.completed_at = datetime.now()
            # 与用户端「确认收货」保持一致：订单首次完成时累加商品销量（支撑热销榜/推荐）
            if order.fruit is not None:
                order.fruit.sales = (order.fruit.sales or 0) + order.quantity
        db.session.commit()
    except Exception:
        db.session.rollback()
        return _reject(task, "保存失败，请稍后重试")

    flash("配送已完成，任务转为只读", "success")
    return _back_to_detail(task)


# ============================================================
# 物流追踪总览（GET）
# ============================================================
@logistics_bp.route("/track")
@logistics_required
def track():
    return views.render_page(
        "物流追踪",
        views.TRACK_BODY,
        active="track",
        rows=services.task_rows(),
    )


# ============================================================
# 冷链温控总览（GET）
# ============================================================
@logistics_bp.route("/temperature")
@logistics_required
def temperature():
    return views.render_page(
        "冷链温控",
        views.TEMPERATURE_BODY,
        active="temperature",
        rows=services.temperature_rows(),
    )
