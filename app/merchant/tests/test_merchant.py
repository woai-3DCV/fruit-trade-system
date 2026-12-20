"""商家端 pytest 用例（B 负责功能，测试由组长统一编写）。

运行方式（项目根目录）：
    python -m pytest app/merchant/tests -v

覆盖重点：
  - 角色权限：未登录/非商家访问商家页面跳登录或 403
  - 商品管理：新增、编辑、上下架切换、参数校验（名称必填/单价>0/库存非负）
  - 商品归属隔离：商家 A 不能操作商家 B 的商品
  - 发货：FIFO 批次扣减、批次库存不足拒绝、生成物流单、订单转运输中
  - 批量发货：数量上限校验、勾选为空拦截
  - 售后审核：同意（待发货退款回补库存）、拒绝（发私信通知）、重复处理拦截
"""
import pytest
from datetime import datetime, timedelta

from app.models import (db, User, Fruit, FruitBatch, Order, AfterSale,
                        Logistics, Message, Complaint)

from app.merchant.routes import dispute_category
from app.merchant.tests.conftest import login


# ============================================================
# 一、角色权限
# ============================================================
class TestPermission:
    @staticmethod
    @pytest.mark.parametrize("url", [
        "/merchant/", "/merchant/fruits", "/merchant/orders",
        "/merchant/aftersale", "/merchant/report",
    ])
    def test_get_requires_login(client, url):
        resp = client.get(url)
        assert resp.status_code == 302
        assert "/login" in resp.headers["Location"]

    @staticmethod
    def test_non_merchant_redirects_to_login(client, users):
        login(client, users["user_id"], role="user")
        resp = client.get("/merchant/")
        assert resp.status_code == 302
        assert "/login" in resp.headers["Location"]

    @staticmethod
    def test_merchant_can_access_home(client, users):
        login(client, users["merchant_id"], role="merchant")
        assert client.get("/merchant/").status_code == 200


# ============================================================
# 二、商品管理
# ============================================================
class TestFruitManage:
    @staticmethod
    def test_new_fruit(client, app, users):
        login(client, users["merchant_id"], role="merchant")
        resp = client.post("/merchant/fruits/new", data={
            "name": "赣南脐橙", "category": "水果", "sub_category": "柑橘",
            "emoji": "🍊", "origin": "江西赣州", "price": "12.5", "stock": "50",
            "is_on_sale": "on",
        }, follow_redirects=True)
        assert "已上架" in resp.get_data(as_text=True)
        with app.app_context():
            f = Fruit.query.filter_by(name="赣南脐橙").first()
            assert f is not None
            assert f.price == 12.5
            assert f.stock == 50
            assert f.is_on_sale is True
            assert f.merchant_id == users["merchant_id"]

    @staticmethod
    def test_new_fruit_name_required(client, app, users):
        login(client, users["merchant_id"], role="merchant")
        client.post("/merchant/fruits/new", data={
            "name": "", "price": "10", "stock": "10",
        }, follow_redirects=True)
        with app.app_context():
            assert Fruit.query.count() == 0

    @staticmethod
    def test_new_fruit_price_positive(client, app, users):
        login(client, users["merchant_id"], role="merchant")
        client.post("/merchant/fruits/new", data={
            "name": "苹果", "price": "0", "stock": "10",
        }, follow_redirects=True)
        with app.app_context():
            assert Fruit.query.count() == 0

    @staticmethod
    def test_new_fruit_stock_non_negative(client, app, users):
        login(client, users["merchant_id"], role="merchant")
        client.post("/merchant/fruits/new", data={
            "name": "苹果", "price": "10", "stock": "-5",
        }, follow_redirects=True)
        with app.app_context():
            assert Fruit.query.count() == 0

    @staticmethod
    def test_edit_fruit(client, app, users):
        with app.app_context():
            f = Fruit(name="苹果", price=10, stock=20, merchant_id=users["merchant_id"])
            db.session.add(f)
            db.session.commit()
            fid = f.id
        login(client, users["merchant_id"], role="merchant")
        resp = client.post(f"/merchant/fruits/{fid}/edit", data={
            "name": "红富士苹果", "price": "15", "stock": "30", "is_on_sale": "on",
        }, follow_redirects=True)
        assert "商品已更新" in resp.get_data(as_text=True)
        with app.app_context():
            f = db.session.get(Fruit, fid)
            assert f.name == "红富士苹果"
            assert f.price == 15
            assert f.stock == 30

    @staticmethod
    def test_toggle_on_sale(client, app, users):
        with app.app_context():
            f = Fruit(name="苹果", price=10, stock=20, merchant_id=users["merchant_id"],
                      is_on_sale=True)
            db.session.add(f)
            db.session.commit()
            fid = f.id
        login(client, users["merchant_id"], role="merchant")
        client.post(f"/merchant/fruits/{fid}/toggle")
        with app.app_context():
            assert db.session.get(Fruit, fid).is_on_sale is False
        client.post(f"/merchant/fruits/{fid}/toggle")
        with app.app_context():
            assert db.session.get(Fruit, fid).is_on_sale is True

    @staticmethod
    def test_fruit_isolation_between_merchants(client, app, users):
        """商家 A 不能编辑/上下架商家 B 的商品。"""
        with app.app_context():
            other = User(username="merchant2", password_hash="x", role="merchant")
            db.session.add(other)
            db.session.commit()
            f = Fruit(name="别人家的苹果", price=10, stock=20, merchant_id=other.id)
            db.session.add(f)
            db.session.commit()
            fid = f.id
        login(client, users["merchant_id"], role="merchant")
        # 编辑：查不到该商品，跳转回列表
        resp = client.post(f"/merchant/fruits/{fid}/edit",
                           data={"name": "篡改", "price": "1", "stock": "1"},
                           follow_redirects=True)
        assert "商品不存在" in resp.get_data(as_text=True)
        with app.app_context():
            assert db.session.get(Fruit, fid).name == "别人家的苹果"
        # 上下架：也不应生效
        client.post(f"/merchant/fruits/{fid}/toggle")
        with app.app_context():
            assert db.session.get(Fruit, fid).is_on_sale is not False


# ============================================================
# 三、发货（FIFO 批次扣减）
# ============================================================
class TestShip:
    @staticmethod
    def _setup_order_and_batches(app, merchant_id, user_id, qty=3):
        """创建待发货订单 + FIFO 批次。"""
        with app.app_context():
            f = Fruit(name="苹果", price=10, stock=100, merchant_id=merchant_id)
            db.session.add(f)
            db.session.commit()
            # 两个批次：早到期优先
            b1 = FruitBatch(fruit_id=f.id, batch_no="B001", origin="山东",
                            pick_date=datetime.now() - timedelta(days=5),
                            expire_date=datetime.now() + timedelta(days=3),
                            stock=2)
            b2 = FruitBatch(fruit_id=f.id, batch_no="B002", origin="山东",
                            pick_date=datetime.now() - timedelta(days=2),
                            expire_date=datetime.now() + timedelta(days=30),
                            stock=10)
            db.session.add_all([b1, b2])
            order = Order(user_id=user_id, fruit_id=f.id, quantity=qty,
                          total_price=10 * qty, status="待发货",
                          address="北京市朝阳区某街道 1 号", paid_at=datetime.now())
            db.session.add(order)
            db.session.commit()
            return {"order_id": order.id, "fruit_id": f.id,
                    "b1_id": b1.id, "b2_id": b2.id}

    def test_ship_success_fifo(self, client, app, users):
        data = self._setup_order_and_batches(app, users["merchant_id"], users["user_id"], qty=3)
        login(client, users["merchant_id"], role="merchant")
        resp = client.post(f"/merchant/orders/{data['order_id']}/ship",
                           data={"courier": "顺丰"}, follow_redirects=True)
        assert "已发货" in resp.get_data(as_text=True)
        with app.app_context():
            order = db.session.get(Order, data["order_id"])
            # 商家发货后订单保持「待发货」，待物流接单才进入「运输中」
            assert order.status == "待发货"
            # FIFO：先扣早到期的 b1(2)，再扣 b2(1)
            assert db.session.get(FruitBatch, data["b1_id"]).stock == 0
            assert db.session.get(FruitBatch, data["b2_id"]).stock == 9
            # 生成物流单（初始「待发货」= 待接单，配送员留空由物流端指派）
            logi = Logistics.query.filter_by(order_id=data["order_id"]).first()
            assert logi is not None
            assert logi.status == "待发货"

    def test_ship_insufficient_batch_stock(self, client, app, users):
        data = self._setup_order_and_batches(app, users["merchant_id"], users["user_id"], qty=50)
        login(client, users["merchant_id"], role="merchant")
        resp = client.post(f"/merchant/orders/{data['order_id']}/ship",
                           follow_redirects=True)
        assert "批次库存不足" in resp.get_data(as_text=True)
        with app.app_context():
            assert db.session.get(Order, data["order_id"]).status == "待发货"
            assert Logistics.query.filter_by(order_id=data["order_id"]).count() == 0

    @staticmethod
    def test_ship_non_pending_order_rejected(client, app, users):
        with app.app_context():
            f = Fruit(name="苹果", price=10, stock=100, merchant_id=users["merchant_id"])
            db.session.add(f)
            db.session.commit()
            order = Order(user_id=users["user_id"], fruit_id=f.id, quantity=1,
                          total_price=10, status="已完成", address="某地")
            db.session.add(order)
            db.session.commit()
            oid = order.id
        login(client, users["merchant_id"], role="merchant")
        resp = client.post(f"/merchant/orders/{oid}/ship", follow_redirects=True)
        assert "订单不存在或不是待发货状态" in resp.get_data(as_text=True)


# ============================================================
# 四、批量发货
# ============================================================
class TestBatchShip:
    @staticmethod
    def test_batch_ship_empty_ids(client, users):
        login(client, users["merchant_id"], role="merchant")
        resp = client.get("/merchant/orders/batch-ship", follow_redirects=True)
        assert "请先勾选要批量发货的订单" in resp.get_data(as_text=True)

    @staticmethod
    def test_batch_ship_over_limit(client, users):
        login(client, users["merchant_id"], role="merchant")
        ids = ",".join(str(i) for i in range(1, 60))
        resp = client.get(f"/merchant/orders/batch-ship?ids={ids}", follow_redirects=True)
        assert "单次批量发货不超过" in resp.get_data(as_text=True)


# ============================================================
# 五、售后审核
# ============================================================
class TestAfterSale:
    @staticmethod
    def _setup_aftersale(app, merchant_id, user_id, order_status="待发货"):
        with app.app_context():
            f = Fruit(name="苹果", price=10, stock=100, merchant_id=merchant_id)
            db.session.add(f)
            db.session.commit()
            order = Order(user_id=user_id, fruit_id=f.id, quantity=2,
                          total_price=20, status=order_status, address="某地")
            db.session.add(order)
            db.session.commit()
            asr = AfterSale(order_id=order.id, user_id=user_id, type="退款",
                            reason="水果坏了", status="待处理")
            db.session.add(asr)
            db.session.commit()
            return {"as_id": asr.id, "order_id": order.id, "fruit_id": f.id}

    def test_approve_pending_refunds_stock(self, client, app, users):
        data = self._setup_aftersale(app, users["merchant_id"], users["user_id"], "待发货")
        with app.app_context():
            f = db.session.get(Fruit, data["fruit_id"])
            f.stock = 50  # 模拟下单已扣库存
            db.session.commit()
        login(client, users["merchant_id"], role="merchant")
        client.post(f"/merchant/aftersale/{data['as_id']}/approve",
                    follow_redirects=True)
        with app.app_context():
            assert db.session.get(AfterSale, data["as_id"]).status == "已同意"
            assert db.session.get(Order, data["order_id"]).status == "已取消"
            # 库存回补 2 件
            assert db.session.get(Fruit, data["fruit_id"]).stock == 52

    def test_reject_requires_reason_and_notifies(self, client, app, users):
        data = self._setup_aftersale(app, users["merchant_id"], users["user_id"], "已完成")
        login(client, users["merchant_id"], role="merchant")
        # 无理由拒绝：不改变状态
        client.post(f"/merchant/aftersale/{data['as_id']}/reject",
                    data={"reason": ""}, follow_redirects=True)
        with app.app_context():
            assert db.session.get(AfterSale, data["as_id"]).status == "待处理"
        # 有理由拒绝
        client.post(f"/merchant/aftersale/{data['as_id']}/reject",
                    data={"reason": "商品完好，不予退款"}, follow_redirects=True)
        with app.app_context():
            assert db.session.get(AfterSale, data["as_id"]).status == "已拒绝"
            # 通过私信通知用户
            msg = Message.query.filter_by(user_id=users["user_id"]).first()
            assert msg is not None
            assert "拒绝理由" in msg.content

    def test_duplicate_process_rejected(self, client, app, users):
        data = self._setup_aftersale(app, users["merchant_id"], users["user_id"], "待发货")
        login(client, users["merchant_id"], role="merchant")
        client.post(f"/merchant/aftersale/{data['as_id']}/approve")
        client.post(f"/merchant/aftersale/{data['as_id']}/approve",
                    follow_redirects=True)
        with app.app_context():
            assert db.session.get(AfterSale, data["as_id"]).status == "已同意"

    def test_aftersale_page_shows_dispute_category(self, client, app, users):
        data = self._setup_aftersale(app, users["merchant_id"], users["user_id"], "已完成")
        with app.app_context():
            record = db.session.get(AfterSale, data["as_id"])
            record.status = "已完成"
            content = ('【售后争议#%d】{"售后单号":%d,"提交方":"商家",'
                       '"纠纷分类":"用户恶意申请售后","纠纷详情":"重复申请","证据图片":[]}'
                       % (record.id, record.id))
            db.session.add(Complaint(user_id=users["merchant_id"],
                                     content=content, status="待处理"))
            db.session.commit()
        login(client, users["merchant_id"], role="merchant")
        html = client.get("/merchant/aftersale").get_data(as_text=True)
        assert dispute_category(content) == "用户恶意申请售后"
        assert "投诉类型：用户恶意申请售后" in html
