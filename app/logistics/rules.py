"""物流端（D 负责）业务规则常量与纯校验函数。

对应《物流端开发与UML大作业实施指南_V2》：
  - 3.2 状态迁移规则（只针对 Logistics.status）
  - 3.3 冷链预警规则（录入保护 -30~50℃，业务预警 0~8℃，预警不落库）
  - 5.3 / 5.4 / 5.5 后端强制校验、参数非空与长度限制

本模块不访问数据库、不依赖 Flask 请求上下文，便于 pytest 直接单元测试。
"""
import math

# ============================================================
# 3.2 Logistics.status 主状态：只有三个，异常预警不新增主状态
# ============================================================
STATUS_PENDING = "待发货"
STATUS_SHIPPING = "运输中"
STATUS_FINISHED = "已完成"

STATUS_VALUES = (STATUS_PENDING, STATUS_SHIPPING, STATUS_FINISHED)

# 唯一合法的迁移表：待发货→运输中、运输中→已完成；已完成为只读终态。
# 禁止「已完成→运输中」「待发货→已完成」等逆向/跳变（V2 3.2）。
ALLOWED_TRANSITIONS = {
    STATUS_PENDING: {STATUS_SHIPPING},
    STATUS_SHIPPING: {STATUS_FINISHED},
    STATUS_FINISHED: set(),
}

# ============================================================
# 3.3 温度两层阈值：录入保护 与 业务预警 不是同一层校验
# ============================================================
TEMP_INPUT_MIN = -30.0   # 录入有效性保护下限
TEMP_INPUT_MAX = 50.0    # 录入有效性保护上限
TEMP_ALERT_MIN = 0.0     # 业务预警下限（课程演示阈值，非行业标准）
TEMP_ALERT_MAX = 8.0     # 业务预警上限（课程演示阈值，非行业标准）

# 与 models.py 字段长度保持一致，超长直接拒绝，避免写库报错
COURIER_MAX_LEN = 64          # Logistics.courier
LOCATION_MAX_LEN = 128        # Logistics.current_location
KEYWORD_MAX_LEN = 64          # 列表查询关键词

# 运输超时近似判断（无 started_at 字段，用订单创建时间近似，报告中标注"模拟"）
TRANSPORT_TIMEOUT_HOURS = 48


def can_transition(current_status, target_status):
    """状态机校验：当前状态是否允许迁移到目标状态。"""
    return target_status in ALLOWED_TRANSITIONS.get(current_status, set())


def is_readonly(status):
    """已完成为只读终态：不允许再接单、更新位置、录入温度（V2 3.2）。"""
    return status == STATUS_FINISHED


def status_badge_class(status):
    """列表/详情页状态徽章配色，沿用共享 style.css 的 badge 类名。"""
    return {
        STATUS_PENDING: "badge-gray",
        STATUS_SHIPPING: "badge-green",
        STATUS_FINISHED: "badge-gray",
    }.get(status, "badge-gray")


def parse_required_text(raw, label, max_len):
    """非空 + 长度校验（V2 5.4：去除首尾空格，不能为空，限制合理长度）。

    返回 (清洗后的文本, 错误信息)；错误信息为 None 表示通过。
    """
    text = (raw or "").strip()
    if not text:
        return None, f"{label}不能为空"
    if len(text) > max_len:
        return None, f"{label}长度不能超过 {max_len} 个字符"
    return text, None


def parse_temperature(raw):
    """温度录入校验（V2 5.5）：必须是数字且落在 -30~50℃ 录入保护区间。

    返回 (温度值, 错误信息)；错误信息为 None 表示通过。
    注意：这里只做"能不能录"，0~8℃ 的业务预警由 evaluate_temperature 负责。
    """
    text = (raw or "").strip()
    if not text:
        return None, "温度不能为空"
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None, "温度必须是数字"
    if not math.isfinite(value):  # 拦截 nan / inf
        return None, "温度必须是有效数字"
    if value < TEMP_INPUT_MIN or value > TEMP_INPUT_MAX:
        return None, (f"温度数值超出合理录入范围"
                      f"（{TEMP_INPUT_MIN:.0f}~{TEMP_INPUT_MAX:.0f}℃）")
    return round(value, 1), None


def evaluate_temperature(value):
    """实时预警计算（V2 3.3）：低于 0℃ 低温预警，高于 8℃ 高温预警。

    只在渲染页面时按最近一条温度计算，不落库、不新增表。
    返回 None（正常）或 {"level": 预警级别, "css": 样式类, "message": 提示文案}。
    """
    if value is None:
        return None
    if value < TEMP_ALERT_MIN:
        return {
            "level": "低温预警",
            "css": "cold",
            "message": f"冷链温度过低（{value}℃ < {TEMP_ALERT_MIN:.0f}℃），请立即检查车厢与包裹",
        }
    if value > TEMP_ALERT_MAX:
        return {
            "level": "高温预警",
            "css": "hot",
            "message": f"冷链温度过高（{value}℃ > {TEMP_ALERT_MAX:.0f}℃），请立即检查车厢与包裹",
        }
    return None


def transport_hours(created_at, now):
    """近似运输时长（V2 3.3 运输超时：48 小时，无 started_at 用订单时间近似）。"""
    if created_at is None or now is None:
        return None
    seconds = (now - created_at).total_seconds()
    if seconds < 0:
        return 0.0
    return round(seconds / 3600.0, 1)
