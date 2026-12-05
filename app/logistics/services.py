"""物流端（D 负责）数据访问辅助。

边界（V2 2.2 / 5.2）：
  - 只查询 Logistics 并 join Order（Order/User 只读核对）；
  - 只写入 Logistics（status / courier / current_location）与 TemperatureLog；
  - 绝不 insert 新建 Logistics，绝不写 Order.status / Order.completed_at。
"""
from datetime import datetime

from sqlalchemy import func, or_

from app.models import db, Logistics, Order, TemperatureLog
from app.logistics import rules


# ============================================================
# 查询：配送任务列表（V2 5.2：Logistics join Order，空数据不报错）
# ============================================================
def query_tasks(status=None, keyword=None):
    """返回 [(Logistics, Order), ...]；status 非法时忽略筛选，关键词做模糊匹配。"""
    query = db.session.query(Logistics, Order).join(
        Order, Logistics.order_id == Order.id
    )

    if status in rules.STATUS_VALUES:
        query = query.filter(Logistics.status == status)

    keyword = (keyword or "").strip()
    if keyword:
        kw = keyword[:rules.KEYWORD_MAX_LEN]
        like = f"%{kw}%"
        conditions = [
            Order.address.like(like),
            Logistics.courier.like(like),
            Logistics.current_location.like(like),
        ]
        if kw.isdigit():  # 支持按订单号精确查询
            conditions.append(Order.id == int(kw))
        query = query.filter(or_(*conditions))

    return query.order_by(Logistics.id.desc()).all()


def get_task(logistics_id):
    """按主键取配送任务，不存在返回 None（路由层统一转 404）。"""
    return db.session.get(Logistics, logistics_id)


def get_order(order_id):
    """按主键取订单（只读核对）。"""
    return db.session.get(Order, order_id)


def status_counts():
    """各状态任务数量，用于首页概览；未知状态一并展示，避免数据被隐藏。"""
    rows = (
        db.session.query(Logistics.status, func.count(Logistics.id))
        .group_by(Logistics.status)
        .all()
    )
    counted = {status: count for status, count in rows}
    result = [(status, counted.pop(status, 0)) for status in rules.STATUS_VALUES]
    result.extend(sorted(counted.items()))
    return result


# ============================================================
# 查询：温度历史与实时预警（V2 3.3 / 5.5，预警只计算不落库）
# ============================================================
def temperature_history(logistics_id, limit=None):
    """温度历史，按记录时间倒序（最新的在前）。"""
    query = TemperatureLog.query.filter_by(logistics_id=logistics_id).order_by(
        TemperatureLog.record_time.desc(), TemperatureLog.id.desc()
    )
    if limit:
        query = query.limit(limit)
    return query.all()


def latest_temperature(logistics_id):
    """最近一条温度记录，无记录返回 None。"""
    history = temperature_history(logistics_id, limit=1)
    return history[0] if history else None


def latest_alert(logistics_id):
    """按最近一条温度实时计算预警，返回 None 表示正常。"""
    latest = latest_temperature(logistics_id)
    if latest is None:
        return None
    return rules.evaluate_temperature(latest.temperature)


# ============================================================
# 视图数据装配：把 ORM 对象转成模板友好的 dict
# ============================================================
def task_row(logistics, order, now=None):
    """单个任务的展示数据；order 可能已不存在，做防御处理。"""
    now = now or datetime.now()
    hours = rules.transport_hours(order.created_at, now) if order else None
    return {
        "id": logistics.id,
        "status": logistics.status,
        "badge": rules.status_badge_class(logistics.status),
        "readonly": rules.is_readonly(logistics.status),
        # 页面按钮可见性只用于展示，服务端仍逐次校验状态（V2 3.2）
        "can_start": logistics.status == rules.STATUS_PENDING,
        "can_update": not rules.is_readonly(logistics.status),
        "can_temperature": not rules.is_readonly(logistics.status),
        "can_complete": logistics.status == rules.STATUS_SHIPPING,
        "courier": logistics.courier or "—",
        "location": logistics.current_location or "—",
        "courier_raw": logistics.courier or "",
        "location_raw": logistics.current_location or "",
        "order_id": order.id if order else "—",
        "address": (order.address or "—") if order else "—",
        "fruit": (order.fruit.name if order and order.fruit else "—"),
        "quantity": order.quantity if order else "—",
        "total_price": order.total_price if order else None,
        "order_status": order.status if order else "—",
        "created_at": order.created_at if order else None,
        "transport_hours": hours,
        # 运输超时提示：仅"运输中"任务判断，规则为模拟值，见 V2 3.3
        "timeout": bool(
            logistics.status == rules.STATUS_SHIPPING
            and hours is not None
            and hours > rules.TRANSPORT_TIMEOUT_HOURS
        ),
    }


def task_rows(status=None, keyword=None):
    now = datetime.now()
    return [task_row(lg, od, now) for lg, od in query_tasks(status, keyword)]


def temperature_row(logistics, order, now=None):
    """温控总览一行：任务 + 最近一条温度 + 实时预警。"""
    row = task_row(logistics, order, now)
    latest = latest_temperature(logistics.id)
    row["temperature"] = latest.temperature if latest else None
    row["record_time"] = latest.record_time if latest else None
    row["alert"] = rules.evaluate_temperature(latest.temperature) if latest else None
    return row


def temperature_rows():
    now = datetime.now()
    return [temperature_row(lg, od, now) for lg, od in query_tasks()]


def temperature_log_rows(logistics_id):
    """温度历史行（详情页表格），带逐条越限标记。"""
    rows = []
    for log in temperature_history(logistics_id):
        rows.append({
            "id": log.id,
            "temperature": log.temperature,
            "record_time": log.record_time,
            "alert": rules.evaluate_temperature(log.temperature),
        })
    return rows
