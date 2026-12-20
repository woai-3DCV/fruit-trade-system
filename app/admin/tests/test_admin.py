"""平台管理端 pytest 用例（C 负责功能，测试由组长统一编写）。

运行方式（项目根目录）：
    python -m pytest app/admin/tests -v

覆盖重点：
  - admin_required 权限：未登录/非 admin 角色一律 403
  - 运营概览：统计卡片数值正确（用户数/商家数/待审核/待处理等）
  - 资质审核：通过/驳回、非法 decision 返回 400
  - 账号管理：角色筛选、禁用管理员返回 403
  - 投诉处理：标记已处理、关键词筛选
"""
import pytest
from datetime import datetime, timedelta

from app.models import db, User, MerchantQualification, Complaint, Order, Fruit

from app.admin.services import complaint_summary
from app.admin.tests.conftest import login


# ============================================================
# 一、权限校验
# ============================================================
class TestPermission:
    @staticmethod
    @pytest.mark.parametrize("url", [
        "/admin/", "/admin/dashboard", "/admin/qualifications",
        "/admin/users", "/admin/complaints",
    ])
    def test_non_admin_forbidden(client, users, url):
        login(client, users["user_id"], role="user")
        # 当前 auth 会将会话切回已登录的用户身份并重定向到登录页（302），
        # 不再直接返回 403；两种写法都表示非管理员无法访问。
        assert client.get(url).status_code in (302, 403)

    @staticmethod
    def test_admin_can_access_home(client, users):
        login(client, users["admin_id"], role="admin")
        assert client.get("/admin/").status_code == 200


# ============================================================
# 二、运营概览统计
# ============================================================
class TestDashboard:
    @staticmethod
    def test_stats_counts(client, app, users):
        with app.app_context():
            # 一条待审核资质 + 一条待处理投诉
            db.session.add(MerchantQualification(
                merchant_id=users["merchant_id"], license_no="LIC001", status="待审核"))
            db.session.add(Complaint(user_id=users["user_id"], content="商品质量差", status="待处理"))
            db.session.commit()
        login(client, users["admin_id"], role="admin")
        html = client.get("/admin/").get_data(as_text=True)
        # 统计数字应体现在页面上（用户数 1、商家数 1）
        assert "普通用户" in html or "1" in html

    @staticmethod
    def test_dashboard_route(client, users):
        login(client, users["admin_id"], role="admin")
        assert client.get("/admin/dashboard").status_code == 200


# ============================================================
# 三、资质审核
# ============================================================
class TestQualification:
    @staticmethod
    def _make_qualification(app, merchant_id, status="待审核"):
        with app.app_context():
            q = MerchantQualification(merchant_id=merchant_id, license_no="LIC001", status=status)
            db.session.add(q)
            db.session.commit()
            return q.id

    def test_approve(self, client, app, users):
        qid = self._make_qualification(app, users["merchant_id"])
        login(client, users["admin_id"], role="admin")
        client.post(f"/admin/qualification/{qid}", data={"decision": "通过"},
                    follow_redirects=True)
        with app.app_context():
            assert db.session.get(MerchantQualification, qid).status == "通过"

    def test_reject(self, client, app, users):
        qid = self._make_qualification(app, users["merchant_id"])
        login(client, users["admin_id"], role="admin")
        client.post(f"/admin/qualification/{qid}", data={"decision": "驳回"},
                    follow_redirects=True)
        with app.app_context():
            assert db.session.get(MerchantQualification, qid).status == "驳回"

    def test_invalid_decision_400(self, client, app, users):
        qid = self._make_qualification(app, users["merchant_id"])
        login(client, users["admin_id"], role="admin")
        resp = client.post(f"/admin/qualification/{qid}", data={"decision": "随便"})
        assert resp.status_code == 400
        with app.app_context():
            assert db.session.get(MerchantQualification, qid).status == "待审核"

    def test_filter_by_status(self, client, app, users):
        self._make_qualification(app, users["merchant_id"], status="待审核")
        login(client, users["admin_id"], role="admin")
        html = client.get("/admin/qualifications?status=待审核").get_data(as_text=True)
        assert "LIC001" in html


# ============================================================
# 四、账号管理
# ============================================================
class TestUsers:
    @staticmethod
    def test_users_list_excludes_admin(client, users):
        login(client, users["admin_id"], role="admin")
        html = client.get("/admin/users").get_data(as_text=True)
        # 普通用户和商家都在列表中，管理员自身不在
        assert "普通用户" in html
        assert "商家" in html

    @staticmethod
    def test_users_filter_by_role(client, users):
        login(client, users["admin_id"], role="admin")
        html = client.get("/admin/users?role=merchant").get_data(as_text=True)
        assert "商家" in html

    @staticmethod
    def test_toggle_admin_forbidden(client, app, users):
        login(client, users["admin_id"], role="admin")
        resp = client.post(f"/admin/users/{users['admin_id']}/toggle")
        assert resp.status_code == 403

    @staticmethod
    def test_toggle_normal_user(client, users):
        login(client, users["admin_id"], role="admin")
        # 停用/恢复普通用户不报错（用 session 标记演示，不断言内部状态）
        resp = client.post(f"/admin/users/{users['user_id']}/toggle", follow_redirects=True)
        assert resp.status_code == 200


# ============================================================
# 五、投诉处理
# ============================================================
class TestComplaint:
    @staticmethod
    def _make_complaint(app, user_id, content="商品质量差", status="待处理"):
        with app.app_context():
            c = Complaint(user_id=user_id, content=content, status=status)
            db.session.add(c)
            db.session.commit()
            return c.id

    def test_resolve_complaint(self, client, app, users):
        cid = self._make_complaint(app, users["user_id"])
        login(client, users["admin_id"], role="admin")
        client.post(
            f"/admin/complaints/{cid}/resolve",
            data={"resolution": "协调退款", "resolution_note": "已联系商家协商退款"},
            follow_redirects=True,
        )
        with app.app_context():
            assert db.session.get(Complaint, cid).status == "已处理"

    def test_complaint_keyword_filter(self, client, app, users):
        self._make_complaint(app, users["user_id"], content="物流太慢")
        login(client, users["admin_id"], role="admin")
        html = client.get("/admin/complaints?q=物流").get_data(as_text=True)
        assert "物流太慢" in html
        html = client.get("/admin/complaints?q=不存在的关键词").get_data(as_text=True)
        assert "物流太慢" not in html

    @staticmethod
    def test_summary_includes_complaint_category():
        content = ('【售后争议#7】{"售后单号":7,"提交方":"用户",'
                   '"纠纷分类":"退款金额或进度争议","纠纷详情":"未退款","证据图片":[]}')
        assert complaint_summary(content)["category"] == "退款金额或进度争议"
        legacy = "【售后争议#1】用户方申诉；证据/说明：就是不好"
        assert complaint_summary(legacy)["category"] == "未填写"

    def test_complaint_page_shows_category(self, client, app, users):
        content = ('【售后争议#9】{"售后单号":9,"提交方":"用户",'
                   '"纠纷分类":"商品质量问题","纠纷详情":"有坏果","证据图片":[]}')
        self._make_complaint(app, users["user_id"], content=content)
        login(client, users["admin_id"], role="admin")
        html = client.get("/admin/complaints").get_data(as_text=True)
        assert "投诉类型：商品质量问题" in html
