"""物流端 pytest 用例（D 负责）。

运行方式（项目根目录）：
    python -m pytest app/logistics/tests -v

覆盖重点（对应 V2 七、测试章节）：
  - 角色权限：未登录跳转登录、非 logistics 角色 403、POST 同样受保护（T02/T03）
  - 状态流转：待发货→运输中、运输中→已完成 合法；跳变/逆向 全部拒绝（T05/T06/T11/T12）
  - 参数合法性：配送员/位置非空与超长、温度非数字/超范围（T07/T10）
  - 查询功能：列表、空状态、状态筛选、关键词、详情、两个总览页（T04）
  - 边界约定：只改 Logistics/TemperatureLog，不写 Order.status/completed_at
"""
import pytest

from app.models import Logistics, db
from app.logistics import rules
from app.logistics.tests.conftest import (
    login,
    order_snapshot,
    task_snapshot,
    temperature_count,
)


# ============================================================
# 一、规则层纯函数单测（不经过 HTTP）
# ============================================================
class TestRules:
    @staticmethod
    def test_allowed_transitions_matrix():
        assert rules.can_transition("待发货", "运输中") is True
        assert rules.can_transition("运输中", "已完成") is True
        assert rules.can_transition("待发货", "已完成") is False
        assert rules.can_transition("运输中", "待发货") is False
        assert rules.can_transition("已完成", "运输中") is False
        assert rules.can_transition("已完成", "已完成") is False

    @staticmethod
    def test_is_readonly_only_finished():
        assert rules.is_readonly("已完成") is True
        assert rules.is_readonly("运输中") is False
        assert rules.is_readonly("待发货") is False

    @staticmethod
    @pytest.mark.parametrize("raw,expected", [
        ("4.2", 4.2),
        ("0", 0.0),
        ("8", 8.0),
        ("-30", -30.0),
        ("50", 50.0),
        (" 12 ", 12.0),
    ])
    def test_parse_temperature_valid(raw, expected):
        value, error = rules.parse_temperature(raw)
        assert error is None
        assert value == pytest.approx(expected)

    @staticmethod
    @pytest.mark.parametrize("raw", ["abc", "", "  ", "nan", "inf", "-30.1", "50.1"])
    def test_parse_temperature_invalid(raw):
        value, error = rules.parse_temperature(raw)
        assert value is None
        assert error

    @staticmethod
    def test_evaluate_temperature_thresholds():
        assert rules.evaluate_temperature(0.0) is None
        assert rules.evaluate_temperature(8.0) is None
        assert rules.evaluate_temperature(4.2) is None
        assert rules.evaluate_temperature(None) is None
        assert rules.evaluate_temperature(-0.1)["level"] == "低温预警"
        assert rules.evaluate_temperature(8.1)["level"] == "高温预警"
        assert rules.evaluate_temperature(12.0)["level"] == "高温预警"

    @staticmethod
    def test_parse_required_text():
        assert rules.parse_required_text("  张三 ", "配送员", 64) == ("张三", None)
        assert rules.parse_required_text("   ", "配送员", 64)[1] == "配送员不能为空"
        assert rules.parse_required_text(None, "配送员", 64)[1] == "配送员不能为空"
        _, error = rules.parse_required_text("张" * 65, "配送员", 64)
        assert error == "配送员长度不能超过 64 个字符"


# ============================================================
# 二、角色权限校验（T02 / T03）
# ============================================================
class TestPermission:
    @staticmethod
    @pytest.mark.parametrize("url", [
        "/logistics/",
        "/logistics/track",
        "/logistics/temperature",
        "/logistics/task/1",
    ])
    def test_get_requires_login(client, sample, url):
        resp = client.get(url)
        assert resp.status_code == 302
        assert "/login" in resp.headers["Location"]

    @staticmethod
    def test_post_without_login_redirect_and_no_change(client, app, sample):
        task_id = sample["task_pending"]
        resp = client.post(f"/logistics/task/{task_id}/start")
        assert resp.status_code == 302
        assert "/login" in resp.headers["Location"]
        assert task_snapshot(app, task_id)["status"] == "待发货"

    @staticmethod
    @pytest.mark.parametrize("role", ["user", "merchant", "admin"])
    @pytest.mark.parametrize("url", ["/logistics/", "/logistics/track", "/logistics/temperature"])
    def test_other_roles_forbidden(client, sample, role, url):
        login(client, role)
        assert client.get(url).status_code == 403

    @staticmethod
    @pytest.mark.parametrize("path,payload", [
        ("start", {}),
        ("update", {"courier": "王五", "current_location": "杭州"}),
        ("temperature", {"temperature": "4.2"}),
        ("complete", {}),
    ])
    def test_other_roles_cannot_post(client, app, sample, path, payload):
        login(client, "user")
        task_id = sample["task_pending"]
        resp = client.post(f"/logistics/task/{task_id}/{path}", data=payload)
        assert resp.status_code == 403
        assert task_snapshot(app, task_id)["status"] == "待发货"
        assert task_snapshot(app, task_id)["courier"] is None

    @staticmethod
    def test_logistics_role_can_view_home(client, sample):
        login(client, "logistics")
        assert client.get("/logistics/").status_code == 200


# ============================================================
# 三、任务列表与查询（T04）
# ============================================================
class TestHomeList:
    @staticmethod
    def test_empty_state(client, app):
        login(client, "logistics")
        resp = client.get("/logistics/")
        assert resp.status_code == 200
        assert "暂无配送任务" in resp.get_data(as_text=True)

    @staticmethod
    def test_list_shows_joined_order_data(client, sample):
        login(client, "logistics")
        html = client.get("/logistics/").get_data(as_text=True)
        assert "杭州市余杭区文一西路 1 号" in html
        assert "上海市浦东新区世纪大道 2 号" in html
        assert "张三" in html          # 配送员
        assert "杭州中转站" in html    # 当前位置
        assert "待发货" in html and "运输中" in html and "已完成" in html

    @staticmethod
    def test_filter_by_status(client, sample):
        login(client, "logistics")
        html = client.get("/logistics/?status=运输中").get_data(as_text=True)
        assert "上海市浦东新区世纪大道 2 号" in html
        assert "杭州市余杭区文一西路 1 号" not in html

    @staticmethod
    def test_filter_by_keyword_matches_address_and_courier(client, sample):
        login(client, "logistics")
        html = client.get("/logistics/?kw=张三").get_data(as_text=True)
        assert "上海市浦东新区世纪大道 2 号" in html
        assert "杭州市余杭区文一西路 1 号" not in html

        html = client.get("/logistics/?kw=北京朝阳").get_data(as_text=True)
        assert "北京市朝阳区建国路 3 号" in html

    @staticmethod
    def test_filter_by_order_id(client, sample):
        login(client, "logistics")
        html = client.get(f"/logistics/?kw={sample['order_shipping_id']}").get_data(as_text=True)
        assert "上海市浦东新区世纪大道 2 号" in html

    @staticmethod
    def test_invalid_status_filter_is_ignored(client, sample):
        login(client, "logistics")
        html = client.get("/logistics/?status=不存在的状态").get_data(as_text=True)
        assert "杭州市余杭区文一西路 1 号" in html
        assert "上海市浦东新区世纪大道 2 号" in html

    @staticmethod
    def test_detail_page_and_404(client, sample):
        login(client, "logistics")
        html = client.get(f"/logistics/task/{sample['task_shipping']}").get_data(as_text=True)
        assert "红富士苹果" in html
        assert "温度历史" in html
        assert client.get("/logistics/task/999999").status_code == 404


# ============================================================
# 四、接单：待发货 → 运输中（T05 / T06）
# ============================================================
class TestStartShipping:
    @staticmethod
    def test_start_success(client, app, sample):
        login(client, "logistics")
        task_id = sample["task_pending"]
        resp = client.post(f"/logistics/task/{task_id}/start", follow_redirects=True)
        assert resp.status_code == 200
        assert "接单成功" in resp.get_data(as_text=True)
        assert task_snapshot(app, task_id)["status"] == "运输中"

    @staticmethod
    def test_start_rejected_when_already_shipping(client, app, sample):
        login(client, "logistics")
        task_id = sample["task_shipping"]
        resp = client.post(f"/logistics/task/{task_id}/start", follow_redirects=True)
        assert "不允许执行接单操作" in resp.get_data(as_text=True)
        assert task_snapshot(app, task_id)["status"] == "运输中"

    @staticmethod
    def test_start_rejected_when_finished(client, app, sample):
        login(client, "logistics")
        task_id = sample["task_done"]
        resp = client.post(f"/logistics/task/{task_id}/start", follow_redirects=True)
        assert "不允许执行接单操作" in resp.get_data(as_text=True)
        assert task_snapshot(app, task_id)["status"] == "已完成"

    @staticmethod
    def test_start_rejects_forced_target_status(client, app, sample):
        """前端多传 status=已完成 也不能跳变。"""
        login(client, "logistics")
        task_id = sample["task_pending"]
        resp = client.post(f"/logistics/task/{task_id}/start",
                           data={"status": "已完成"}, follow_redirects=True)
        assert "只允许将配送状态置为「运输中」" in resp.get_data(as_text=True)
        assert task_snapshot(app, task_id)["status"] == "待发货"

    @staticmethod
    def test_start_rejects_get(client, app, sample):
        login(client, "logistics")
        task_id = sample["task_pending"]
        assert client.get(f"/logistics/task/{task_id}/start").status_code == 405
        assert task_snapshot(app, task_id)["status"] == "待发货"


# ============================================================
# 五、更新配送员与当前位置（T07 / T12）
# ============================================================
class TestUpdateLocation:
    @staticmethod
    def test_update_success(client, app, sample):
        login(client, "logistics")
        task_id = sample["task_shipping"]
        resp = client.post(f"/logistics/task/{task_id}/update",
                           data={"courier": " 王五 ", "current_location": " 宁波分拨中心 "},
                           follow_redirects=True)
        assert "配送信息已更新" in resp.get_data(as_text=True)
        snap = task_snapshot(app, task_id)
        assert snap["courier"] == "王五"          # 首尾空格已去除
        assert snap["location"] == "宁波分拨中心"

    @staticmethod
    @pytest.mark.parametrize("payload,expect", [
        ({"courier": "", "current_location": "宁波"}, "配送员不能为空"),
        ({"courier": "   ", "current_location": "宁波"}, "配送员不能为空"),
        ({"courier": "王五", "current_location": "  "}, "当前位置不能为空"),
        ({"courier": "王五"}, "当前位置不能为空"),
        ({"current_location": "宁波"}, "配送员不能为空"),
    ])
    def test_empty_field_rejected(client, app, sample, payload, expect):
        login(client, "logistics")
        task_id = sample["task_pending"]
        resp = client.post(f"/logistics/task/{task_id}/update", data=payload,
                           follow_redirects=True)
        assert expect in resp.get_data(as_text=True)
        assert task_snapshot(app, task_id)["courier"] is None

    @staticmethod
    def test_too_long_rejected(client, app, sample):
        login(client, "logistics")
        task_id = sample["task_pending"]
        resp = client.post(f"/logistics/task/{task_id}/update",
                           data={"courier": "张" * 65, "current_location": "宁波"},
                           follow_redirects=True)
        assert "配送员长度不能超过 64 个字符" in resp.get_data(as_text=True)
        assert task_snapshot(app, task_id)["courier"] is None

    @staticmethod
    def test_finished_task_is_readonly(client, app, sample):
        login(client, "logistics")
        task_id = sample["task_done"]
        resp = client.post(f"/logistics/task/{task_id}/update",
                           data={"courier": "赵六", "current_location": "天津"},
                           follow_redirects=True)
        assert "任务已完成，页面只读" in resp.get_data(as_text=True)
        snap = task_snapshot(app, task_id)
        assert snap["courier"] == "李四"
        assert snap["location"] == "北京朝阳营业点"

    @staticmethod
    def test_detail_hides_forms_for_finished_task(client, sample):
        login(client, "logistics")
        html = client.get(f"/logistics/task/{sample['task_done']}").get_data(as_text=True)
        # 已完成任务不渲染任何写操作表单
        assert 'name="courier"' not in html
        assert 'name="temperature"' not in html
        assert 'name="status"' not in html
        assert "终态只读" in html


# ============================================================
# 六、温度录入与实时预警（T08 / T09 / T10 / T12）
# ============================================================
class TestTemperature:
    @staticmethod
    def test_normal_temperature_saved(client, app, sample):
        login(client, "logistics")
        task_id = sample["task_shipping"]
        before = temperature_count(app, task_id)
        resp = client.post(f"/logistics/task/{task_id}/temperature",
                           data={"temperature": "4.2"}, follow_redirects=True)
        assert "温度记录已保存" in resp.get_data(as_text=True)
        assert temperature_count(app, task_id) == before + 1

    @staticmethod
    @pytest.mark.parametrize("value,wording", [
        ("12", "高温预警"),
        ("-5", "低温预警"),
        ("8.1", "高温预警"),
        ("-0.1", "低温预警"),
    ])
    def test_alert_temperature_saved_and_warned(client, app, sample, value, wording):
        login(client, "logistics")
        task_id = sample["task_shipping"]
        before = temperature_count(app, task_id)
        resp = client.post(f"/logistics/task/{task_id}/temperature",
                           data={"temperature": value}, follow_redirects=True)
        html = resp.get_data(as_text=True)
        assert wording in html                       # flash 弹窗 + 详情页实时预警横幅
        assert temperature_count(app, task_id) == before + 1
        # 预警不落库：温度记录只多一条，Logistics 本身不被改动
        assert task_snapshot(app, task_id)["status"] == "运输中"

    @staticmethod
    @pytest.mark.parametrize("value,expect", [
        ("abc", "温度必须是数字"),
        ("", "温度不能为空"),
        ("60", "温度数值超出合理录入范围"),
        ("-31", "温度数值超出合理录入范围"),
    ])
    def test_invalid_temperature_rejected(client, app, sample, value, expect):
        login(client, "logistics")
        task_id = sample["task_pending"]
        before = temperature_count(app, task_id)
        resp = client.post(f"/logistics/task/{task_id}/temperature",
                           data={"temperature": value}, follow_redirects=True)
        assert expect in resp.get_data(as_text=True)
        assert temperature_count(app, task_id) == before

    @staticmethod
    def test_boundary_values_are_normal(client, app, sample):
        login(client, "logistics")
        task_id = sample["task_pending"]
        for value in ("0", "8"):
            resp = client.post(f"/logistics/task/{task_id}/temperature",
                               data={"temperature": value}, follow_redirects=True)
            assert "冷链状态正常" in resp.get_data(as_text=True)
        assert temperature_count(app, task_id) == 2

    @staticmethod
    def test_finished_task_cannot_add_temperature(client, app, sample):
        login(client, "logistics")
        task_id = sample["task_done"]
        before = temperature_count(app, task_id)
        resp = client.post(f"/logistics/task/{task_id}/temperature",
                           data={"temperature": "4.2"}, follow_redirects=True)
        assert "任务已完成，页面只读" in resp.get_data(as_text=True)
        assert temperature_count(app, task_id) == before

    @staticmethod
    def test_temperature_page_shows_alert(client, sample):
        login(client, "logistics")
        html = client.get("/logistics/temperature").get_data(as_text=True)
        assert "冷链温控总览" in html
        assert "高温预警" in html

    @staticmethod
    def test_detail_banner_from_latest_log(client, sample):
        login(client, "logistics")
        html = client.get(f"/logistics/task/{sample['task_shipping']}").get_data(as_text=True)
        assert "实时高温预警" in html
        assert "不写入数据库" in html


# ============================================================
# 七、完成配送：运输中 → 已完成（T11）
# ============================================================
class TestCompleteDelivery:
    @staticmethod
    def test_complete_success(client, app, sample):
        login(client, "logistics")
        task_id = sample["task_shipping"]
        resp = client.post(f"/logistics/task/{task_id}/complete", follow_redirects=True)
        assert "配送已完成" in resp.get_data(as_text=True)
        assert task_snapshot(app, task_id)["status"] == "已完成"

    @staticmethod
    def test_complete_rejected_from_pending(client, app, sample):
        login(client, "logistics")
        task_id = sample["task_pending"]
        resp = client.post(f"/logistics/task/{task_id}/complete", follow_redirects=True)
        assert "不允许直接完成配送" in resp.get_data(as_text=True)
        assert task_snapshot(app, task_id)["status"] == "待发货"

    @staticmethod
    def test_complete_rejected_when_already_finished(client, app, sample):
        login(client, "logistics")
        task_id = sample["task_done"]
        resp = client.post(f"/logistics/task/{task_id}/complete", follow_redirects=True)
        assert "不允许直接完成配送" in resp.get_data(as_text=True)
        assert task_snapshot(app, task_id)["status"] == "已完成"

    @staticmethod
    def test_complete_syncs_order_status(app, client, sample):
        """完成配送仅将物流单置为「已完成」，订单保持「运输中」。

        按真实购物流程，快递送达后由买家手动「确认收货」，
        买家迟迟不确认系统才自动确认。销量累加统一在用户端「确认收货」时进行。
        """
        login(client, "logistics")
        task_id = sample["task_shipping"]
        order_id = sample["order_shipping_id"]
        before = order_snapshot(app, order_id)
        assert before["status"] == "运输中"          # 前置条件：订单当前在运输中
        client.post(f"/logistics/task/{task_id}/complete")
        after = order_snapshot(app, order_id)
        assert after["status"] == "运输中"           # 订单保持运输中，等用户手动确认收货
        assert after["completed_at"] is None         # 不自动记录完成时间

    @staticmethod
    def test_finished_task_cannot_restart(client, app, sample):
        login(client, "logistics")
        task_id = sample["task_shipping"]
        client.post(f"/logistics/task/{task_id}/complete")
        client.post(f"/logistics/task/{task_id}/start", follow_redirects=True)
        assert task_snapshot(app, task_id)["status"] == "已完成"


# ============================================================
# 八、物流追踪总览 + 数据边界
# ============================================================
class TestTrackAndBoundary:
    @staticmethod
    def test_track_page(client, sample):
        login(client, "logistics")
        html = client.get("/logistics/track").get_data(as_text=True)
        assert "物流追踪总览" in html
        assert "杭州中转站" in html
        assert "超时" in html      # 运输中任务下单 60 小时前，> 48 小时近似超时

    @staticmethod
    def test_track_empty_state(client, app):
        login(client, "logistics")
        html = client.get("/logistics/track").get_data(as_text=True)
        assert "暂无配送任务" in html

    @staticmethod
    def test_no_logistics_record_created(client, app, sample):
        """物流端绝不 insert 新 Logistics（V2 1.2 / 2.2）。"""
        login(client, "logistics")
        with app.app_context():
            before = Logistics.query.count()
        task_id = sample["task_pending"]
        client.post(f"/logistics/task/{task_id}/start")
        client.post(f"/logistics/task/{task_id}/update",
                    data={"courier": "王五", "current_location": "宁波"})
        client.post(f"/logistics/task/{task_id}/temperature", data={"temperature": "4.2"})
        with app.app_context():
            assert Logistics.query.count() == before

    @staticmethod
    def test_pages_are_inline_not_template_render(client, sample):
        """页面由内联视图渲染：不应出现 templates/logistics/home.html 的静态示例数据。"""
        login(client, "logistics")
        html = client.get("/logistics/").get_data(as_text=True)
        # 旧模板 templates/logistics/home.html 中的静态示例数据不应再出现
        assert "20261123001" not in html
        assert "这里展示物流端" not in html
        assert "配送任务" in html
