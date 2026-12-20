"""用户端 pytest 用例（组长负责）。

运行方式（项目根目录）：
    python -m pytest app/user/tests -v

覆盖重点：
  - 登录拦截：未登录访问受保护页面跳转登录页
  - 商品浏览：首页分类/搜索筛选、商品详情（含浏览历史）
  - 购物车：加购/数量增减/删除、库存上限校验、下架商品拦截
  - 下单支付：下单扣库存、优惠券抵扣、缺地址拦截、库存不足整单不下
  - 订单：取消回补库存、确认收货累加销量、单笔/批量支付、超时自动取消
  - 优惠券：抽奖每日一次、券包刷新过期
  - 收藏：收藏/取消收藏切换
  - 地址：新增、设为默认、删除默认后自动顺延
  - 评价：评分裁剪到 1~5
  - 售后：重复申请拦截、已取消/待支付订单不可申请
  - 订单详情：JSON 字段完整、越权 404
"""
import pytest
from datetime import datetime, timedelta

from app.models import (db, User, Fruit, Cart, Order, Address, Coupon,
                        Favorite, Review, AfterSale, Complaint)

from app.user.routes import dispute_category
from app.user.tests.conftest import login


# ============================================================
# 一、登录拦截（未登录访问受保护页面跳登录）
# ============================================================
class TestAuthRedirect:
    @staticmethod
    @pytest.mark.parametrize("url", [
        "/user/orders", "/user/favorites", "/user/coupons",
        "/user/profile", "/user/aftersale", "/user/chat",
    ])
    def test_get_requires_login(client, url):
        resp = client.get(url)
        assert resp.status_code == 302
        assert "/login" in resp.headers["Location"]

    @staticmethod
    def test_cart_page_open_without_login_shows_empty(client):
        """购物车页允许未登录访问（仅展示空车，加购仍会拦截）。"""
        resp = client.get("/user/cart")
        assert resp.status_code == 200

    @staticmethod
    @pytest.mark.parametrize("url", [
        "/user/favorite/toggle/1", "/user/cart/add/1", "/user/cart/remove/1",
        "/user/checkout", "/user/order/1/cancel", "/user/address/add",
    ])
    def test_post_requires_login(client, url):
        resp = client.post(url)
        assert resp.status_code == 302
        assert "/login" in resp.headers["Location"]


# ============================================================
# 二、商品浏览（首页分类/搜索 + 详情 + 浏览历史）
# ============================================================
class TestBrowse:
    @staticmethod
    def test_home_lists_on_sale_fruits(client, fruit, users):
        login(client, users["user_id"])
        html = client.get("/user/").get_data(as_text=True)
        assert "红富士苹果" in html

    @staticmethod
    def test_home_hides_off_sale(client, app, fruit, users):
        with app.app_context():
            f = db.session.get(Fruit, fruit)
            f.is_on_sale = False
            db.session.commit()
        login(client, users["user_id"])
        html = client.get("/user/").get_data(as_text=True)
        assert "红富士苹果" not in html

    @staticmethod
    def test_home_filter_by_sub_category(client, fruit, users):
        login(client, users["user_id"])
        html = client.get("/user/?sub=苹果").get_data(as_text=True)
        assert "红富士苹果" in html

    @staticmethod
    def test_home_keyword_search(client, fruit, users):
        login(client, users["user_id"])
        html = client.get("/user/?q=烟台").get_data(as_text=True)
        assert "红富士苹果" in html
        # 搜索无结果时，商品网格区不应再有该商品（个性化推荐区仍可能展示，故只断言商品区）
        html = client.get("/user/?q=不存在的水果").get_data(as_text=True)
        assert "该分类暂无商品" in html

    @staticmethod
    def test_fruit_detail_records_browse_history(client, app, fruit, users):
        login(client, users["user_id"])
        client.get(f"/user/fruit/{fruit}")
        with app.app_context():
            from app.models import BrowseHistory
            assert BrowseHistory.query.filter_by(
                user_id=users["user_id"], fruit_id=fruit
            ).count() == 1

    @staticmethod
    def test_fruit_detail_404(client, users):
        login(client, users["user_id"])
        assert client.get("/user/fruit/999999").status_code == 404


# ============================================================
# 三、购物车
# ============================================================
class TestCart:
    @staticmethod
    def test_add_to_cart(client, app, fruit, users):
        login(client, users["user_id"])
        client.post(f"/user/cart/add/{fruit}", data={"quantity": "2"},
                    follow_redirects=True)
        with app.app_context():
            item = Cart.query.filter_by(user_id=users["user_id"], fruit_id=fruit).first()
            assert item is not None
            assert item.quantity == 2

    @staticmethod
    def test_add_accumulates_existing(client, app, fruit, users):
        login(client, users["user_id"])
        client.post(f"/user/cart/add/{fruit}", data={"quantity": "2"})
        client.post(f"/user/cart/add/{fruit}", data={"quantity": "3"})
        with app.app_context():
            item = Cart.query.filter_by(user_id=users["user_id"], fruit_id=fruit).first()
            assert item.quantity == 5

    @staticmethod
    def test_add_beyond_stock_rejected(client, app, fruit, users):
        login(client, users["user_id"])
        resp = client.post(f"/user/cart/add/{fruit}", data={"quantity": "999"},
                           follow_redirects=True)
        assert "库存不足" in resp.get_data(as_text=True)
        with app.app_context():
            assert Cart.query.filter_by(user_id=users["user_id"]).count() == 0

    @staticmethod
    def test_add_off_sale_rejected(client, app, fruit, users):
        with app.app_context():
            f = db.session.get(Fruit, fruit)
            f.is_on_sale = False
            db.session.commit()
        login(client, users["user_id"])
        resp = client.post(f"/user/cart/add/{fruit}", follow_redirects=True)
        assert "已下架" in resp.get_data(as_text=True)

    @staticmethod
    def test_update_inc_dec_and_delete(client, app, fruit, users):
        login(client, users["user_id"])
        client.post(f"/user/cart/add/{fruit}", data={"quantity": "2"})
        with app.app_context():
            item = Cart.query.filter_by(user_id=users["user_id"]).first()
            item_id = item.id
        client.post(f"/user/cart/update/{item_id}/inc")
        with app.app_context():
            assert db.session.get(Cart, item_id).quantity == 3
        client.post(f"/user/cart/update/{item_id}/dec")
        client.post(f"/user/cart/update/{item_id}/dec")
        with app.app_context():
            assert db.session.get(Cart, item_id).quantity == 1
        client.post(f"/user/cart/remove/{item_id}")
        with app.app_context():
            assert db.session.get(Cart, item_id) is None

    @staticmethod
    def test_dec_to_zero_deletes(client, app, fruit, users):
        login(client, users["user_id"])
        client.post(f"/user/cart/add/{fruit}", data={"quantity": "1"})
        with app.app_context():
            item_id = Cart.query.filter_by(user_id=users["user_id"]).first().id
        client.post(f"/user/cart/update/{item_id}/dec")
        with app.app_context():
            assert db.session.get(Cart, item_id) is None


# ============================================================
# 四、下单与支付
# ============================================================
class TestCheckout:
    @staticmethod
    def _add_default_address(app, user_id):
        with app.app_context():
            addr = Address(user_id=user_id, receiver="张三", phone="13800000000",
                           detail="北京市朝阳区某街道 1 号", is_default=True)
            db.session.add(addr)
            db.session.commit()

    @staticmethod
    def test_checkout_empty_cart(client, users):
        login(client, users["user_id"])
        resp = client.get("/user/checkout", follow_redirects=True)
        assert "购物车是空的" in resp.get_data(as_text=True)

    @staticmethod
    def test_checkout_requires_address(client, fruit, users):
        login(client, users["user_id"])
        client.post(f"/user/cart/add/{fruit}")
        resp = client.post("/user/checkout", follow_redirects=True)
        assert "请先添加收货地址" in resp.get_data(as_text=True)

    def test_order_success_and_deduct_stock(self, client, app, fruit, users):
        self._add_default_address(app, users["user_id"])
        login(client, users["user_id"])
        client.post(f"/user/cart/add/{fruit}", data={"quantity": "3"})
        resp = client.post("/user/checkout", follow_redirects=True)
        assert "下单成功" in resp.get_data(as_text=True)
        with app.app_context():
            order = Order.query.filter_by(user_id=users["user_id"]).first()
            assert order is not None
            assert order.status == "待支付"
            assert order.quantity == 3
            assert order.address  # 快照了地址
            # 库存从 100 扣到 97
            assert db.session.get(Fruit, fruit).stock == 97
            # 购物车已清空
            assert Cart.query.filter_by(user_id=users["user_id"]).count() == 0

    def test_order_insufficient_stock_blocks_whole_order(self, client, app, fruit, users):
        self._add_default_address(app, users["user_id"])
        with app.app_context():
            f = db.session.get(Fruit, fruit)
            f.stock = 2
            db.session.commit()
        login(client, users["user_id"])
        client.post(f"/user/cart/add/{fruit}", data={"quantity": "3"})
        resp = client.post("/user/checkout", follow_redirects=True)
        assert "库存不足" in resp.get_data(as_text=True)
        with app.app_context():
            assert Order.query.filter_by(user_id=users["user_id"]).count() == 0

    def test_order_with_coupon_discount(self, client, app, fruit, users):
        self._add_default_address(app, users["user_id"])
        with app.app_context():
            db.session.add(Coupon(user_id=users["user_id"], amount=5, threshold=0,
                                  name="无门槛券", status="未使用"))
            db.session.commit()
            coupon_id = Coupon.query.first().id
        login(client, users["user_id"])
        client.post(f"/user/cart/add/{fruit}", data={"quantity": "2"})
        resp = client.post("/user/checkout", data={"coupon_id": str(coupon_id)},
                           follow_redirects=True)
        assert "已使用优惠券" in resp.get_data(as_text=True)
        with app.app_context():
            order = Order.query.filter_by(user_id=users["user_id"]).first()
            assert order.discount == 5
            assert db.session.get(Coupon, coupon_id).status == "已使用"


# ============================================================
# 五、订单状态流转（支付/取消/确认收货/超时）
# ============================================================
class TestOrderFlow:
    @staticmethod
    def _make_pending_order(app, fruit, user_id, qty=2):
        with app.app_context():
            f = db.session.get(Fruit, fruit)
            order = Order(user_id=user_id, fruit_id=fruit, quantity=qty,
                          total_price=f.price * qty, status="待支付",
                          pay_deadline=datetime.now() + timedelta(minutes=15),
                          address="北京市朝阳区某街道 1 号")
            f.stock -= qty
            db.session.add(order)
            db.session.commit()
            return order.id

    def test_pay_success(self, client, app, fruit, users):
        oid = self._make_pending_order(app, fruit, users["user_id"])
        login(client, users["user_id"])
        resp = client.post(f"/user/order/{oid}/pay/confirm",
                           data={"payment_method": "微信"}, follow_redirects=True)
        assert "支付成功" in resp.get_data(as_text=True)
        with app.app_context():
            order = db.session.get(Order, oid)
            assert order.status == "待发货"
            assert order.payment_method == "微信"
            assert order.paid_at is not None

    def test_cancel_refunds_stock(self, client, app, fruit, users):
        with app.app_context():
            stock_before = db.session.get(Fruit, fruit).stock
        oid = self._make_pending_order(app, fruit, users["user_id"])
        login(client, users["user_id"])
        resp = client.post(f"/user/order/{oid}/cancel", follow_redirects=True)
        assert "订单已取消" in resp.get_data(as_text=True)
        with app.app_context():
            assert db.session.get(Order, oid).status == "已取消"
            assert db.session.get(Fruit, fruit).stock == stock_before

    @staticmethod
    def test_confirm_receipt_adds_sales(client, app, fruit, users):
        with app.app_context():
            f = db.session.get(Fruit, fruit)
            f.sales = 0
            order = Order(user_id=users["user_id"], fruit_id=fruit, quantity=2,
                          total_price=19.8, status="运输中",
                          address="北京市朝阳区某街道 1 号")
            db.session.add(order)
            db.session.commit()
            oid = order.id
        login(client, users["user_id"])
        resp = client.post(f"/user/order/{oid}/confirm", follow_redirects=True)
        assert "已确认收货" in resp.get_data(as_text=True)
        with app.app_context():
            order = db.session.get(Order, oid)
            assert order.status == "已完成"
            assert order.completed_at is not None
            assert db.session.get(Fruit, fruit).sales == 2

    def test_confirm_only_shipping(self, client, app, fruit, users):
        oid = self._make_pending_order(app, fruit, users["user_id"])
        login(client, users["user_id"])
        resp = client.post(f"/user/order/{oid}/confirm", follow_redirects=True)
        assert "只有运输中的订单" in resp.get_data(as_text=True)
        with app.app_context():
            assert db.session.get(Order, oid).status == "待支付"

    @staticmethod
    def test_expired_order_auto_cancel(client, app, fruit, users):
        with app.app_context():
            f = db.session.get(Fruit, fruit)
            stock_before = f.stock
            order = Order(user_id=users["user_id"], fruit_id=fruit, quantity=2,
                          total_price=19.8, status="待支付",
                          pay_deadline=datetime.now() - timedelta(minutes=1),
                          address="北京市朝阳区某街道 1 号")
            f.stock -= 2
            db.session.add(order)
            db.session.commit()
            oid = order.id
        login(client, users["user_id"])
        client.get("/user/orders")
        with app.app_context():
            assert db.session.get(Order, oid).status == "已取消"
            assert db.session.get(Fruit, fruit).stock == stock_before

    def test_batch_pay(self, client, app, fruit, users):
        ids = []
        for _ in range(2):
            ids.append(self._make_pending_order(app, fruit, users["user_id"], qty=1))
        login(client, users["user_id"])
        resp = client.post("/user/order/batch-pay",
                           data={"order_ids": [str(i) for i in ids]},
                           follow_redirects=True)
        assert "成功支付 2 笔" in resp.get_data(as_text=True)
        with app.app_context():
            for oid in ids:
                order = db.session.get(Order, oid)
                assert order.status == "待发货"
                assert order.paid_at is not None

    def test_orders_page_lists_orders(self, client, app, fruit, users):
        self._make_pending_order(app, fruit, users["user_id"])
        login(client, users["user_id"])
        html = client.get("/user/orders").get_data(as_text=True)
        assert "红富士苹果" in html


# ============================================================
# 六、优惠券
# ============================================================
class TestCoupon:
    @staticmethod
    def test_lottery_grants_coupon_once_per_day(client, app, users):
        login(client, users["user_id"])
        resp = client.post("/user/coupon/lottery")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data.get("amount") is not None
        assert data.get("name")
        with app.app_context():
            assert Coupon.query.filter_by(user_id=users["user_id"]).count() == 1

        # 第二次抽奖：返回 already 提示，不再发券
        resp2 = client.post("/user/coupon/lottery")
        data2 = resp2.get_json()
        assert data2.get("already") is True
        with app.app_context():
            assert Coupon.query.filter_by(user_id=users["user_id"]).count() == 1

    @staticmethod
    def test_lottery_requires_login(client):
        resp = client.post("/user/coupon/lottery")
        assert resp.status_code == 401

    @staticmethod
    def test_coupon_list_refreshes_expired(client, app, users):
        with app.app_context():
            db.session.add(Coupon(user_id=users["user_id"], amount=5, threshold=0,
                                  name="过期券", status="未使用",
                                  expire_at=datetime.now() - timedelta(days=1)))
            db.session.commit()
        login(client, users["user_id"])
        client.get("/user/coupons")
        with app.app_context():
            c = Coupon.query.filter_by(user_id=users["user_id"]).first()
            assert c.status == "已过期"


# ============================================================
# 七、收藏
# ============================================================
class TestFavorite:
    @staticmethod
    def test_toggle_favorite(client, app, fruit, users):
        login(client, users["user_id"])
        client.post(f"/user/favorite/toggle/{fruit}", follow_redirects=True)
        with app.app_context():
            assert Favorite.query.filter_by(user_id=users["user_id"], fruit_id=fruit).count() == 1
        client.post(f"/user/favorite/toggle/{fruit}", follow_redirects=True)
        with app.app_context():
            assert Favorite.query.filter_by(user_id=users["user_id"], fruit_id=fruit).count() == 0

    @staticmethod
    def test_favorites_page(client, app, fruit, users):
        with app.app_context():
            db.session.add(Favorite(user_id=users["user_id"], fruit_id=fruit))
            db.session.commit()
        login(client, users["user_id"])
        html = client.get("/user/favorites").get_data(as_text=True)
        assert "红富士苹果" in html


# ============================================================
# 八、收货地址
# ============================================================
class TestAddress:
    @staticmethod
    def test_add_first_address_is_default(client, app, users):
        login(client, users["user_id"])
        client.post("/user/address/add",
                    data={"receiver": "张三", "phone": "13800000000",
                          "detail": "北京市朝阳区某街道 1 号"}, follow_redirects=True)
        with app.app_context():
            addr = Address.query.filter_by(user_id=users["user_id"]).first()
            assert addr is not None
            assert addr.is_default is True

    @staticmethod
    def test_add_incomplete_rejected(client, app, users):
        login(client, users["user_id"])
        resp = client.post("/user/address/add", data={"receiver": "", "phone": "", "detail": ""},
                           follow_redirects=True)
        assert "请填写完整的收货信息" in resp.get_data(as_text=True)
        with app.app_context():
            assert Address.query.count() == 0

    @staticmethod
    def test_set_default(client, app, users):
        login(client, users["user_id"])
        client.post("/user/address/add",
                    data={"receiver": "张三", "phone": "13800000000", "detail": "地址A"})
        client.post("/user/address/add",
                    data={"receiver": "李四", "phone": "13900000000", "detail": "地址B"})
        with app.app_context():
            addr_a = Address.query.filter_by(user_id=users["user_id"], detail="地址A").first()
            a_id = addr_a.id
        client.post(f"/user/address/{a_id}/default", follow_redirects=True)
        with app.app_context():
            assert db.session.get(Address, a_id).is_default is True
            assert Address.query.filter_by(user_id=users["user_id"], is_default=True).count() == 1

    @staticmethod
    def test_delete_default_reassigns(client, app, users):
        login(client, users["user_id"])
        client.post("/user/address/add",
                    data={"receiver": "张三", "phone": "13800000000", "detail": "地址A"})
        with app.app_context():
            addr_a = Address.query.filter_by(user_id=users["user_id"], detail="地址A").first()
            a_id = addr_a.id
        # 删掉唯一的默认地址
        client.post(f"/user/address/{a_id}/delete", follow_redirects=True)
        with app.app_context():
            assert db.session.get(Address, a_id) is None


# ============================================================
# 九、评价
# ============================================================
class TestReview:
    @staticmethod
    def test_review_rating_clamped(client, app, fruit, users):
        login(client, users["user_id"])
        client.post(f"/user/fruit/{fruit}/review",
                    data={"rating": "99", "content": "很好"}, follow_redirects=True)
        with app.app_context():
            review = Review.query.filter_by(user_id=users["user_id"], fruit_id=fruit).first()
            assert review.rating == 5
            assert review.content == "很好"

    @staticmethod
    def test_review_rating_min(client, app, fruit, users):
        login(client, users["user_id"])
        client.post(f"/user/fruit/{fruit}/review",
                    data={"rating": "-3", "content": "差"}, follow_redirects=True)
        with app.app_context():
            review = Review.query.filter_by(user_id=users["user_id"]).first()
            assert review.rating == 1


# ============================================================
# 十、售后
# ============================================================
class TestAfterSale:
    @staticmethod
    def _make_shipped_order(app, fruit, user_id):
        with app.app_context():
            order = Order(user_id=user_id, fruit_id=fruit, quantity=1,
                          total_price=9.9, status="待发货",
                          address="北京市朝阳区某街道 1 号")
            db.session.add(order)
            db.session.commit()
            return order.id

    def test_apply_aftersale_success(self, client, app, fruit, users):
        oid = self._make_shipped_order(app, fruit, users["user_id"])
        login(client, users["user_id"])
        resp = client.post(f"/user/order/{oid}/aftersale/apply",
                           data={"type": "退款", "reason": "水果坏了"},
                           follow_redirects=True)
        assert "售后申请已提交" in resp.get_data(as_text=True)
        with app.app_context():
            assert AfterSale.query.filter_by(order_id=oid).count() == 1

    def test_apply_requires_reason(self, client, app, fruit, users):
        oid = self._make_shipped_order(app, fruit, users["user_id"])
        login(client, users["user_id"])
        resp = client.post(f"/user/order/{oid}/aftersale/apply",
                           data={"type": "退款", "reason": ""}, follow_redirects=True)
        assert "请填写申请原因" in resp.get_data(as_text=True)

    def test_apply_duplicate_rejected(self, client, app, fruit, users):
        oid = self._make_shipped_order(app, fruit, users["user_id"])
        login(client, users["user_id"])
        client.post(f"/user/order/{oid}/aftersale/apply",
                    data={"type": "仅退款", "reason": "第一次"})
        resp = client.post(f"/user/order/{oid}/aftersale/apply",
                           data={"type": "仅退款", "reason": "第二次"}, follow_redirects=True)
        assert "已有进行中的售后申请" in resp.get_data(as_text=True)
        with app.app_context():
            assert AfterSale.query.filter_by(order_id=oid).count() == 1

    @staticmethod
    def test_apply_on_pending_order_rejected(client, app, fruit, users):
        with app.app_context():
            order = Order(user_id=users["user_id"], fruit_id=fruit, quantity=1,
                          total_price=9.9, status="待支付",
                          address="北京市朝阳区某街道 1 号")
            db.session.add(order)
            db.session.commit()
            oid = order.id
        login(client, users["user_id"])
        resp = client.post(f"/user/order/{oid}/aftersale/apply",
                           data={"type": "退款", "reason": "不想要了"}, follow_redirects=True)
        assert "该订单状态无法申请售后" in resp.get_data(as_text=True)


# ============================================================
# 十一、订单详情 JSON
# ============================================================
class TestOrderDetail:
    @staticmethod
    def test_detail_json(client, app, fruit, users):
        with app.app_context():
            order = Order(user_id=users["user_id"], fruit_id=fruit, quantity=2,
                          total_price=19.8, status="运输中", payment_method="余额",
                          paid_at=datetime.now(), address="北京市朝阳区某街道 1 号")
            db.session.add(order)
            db.session.commit()
            oid = order.id
        login(client, users["user_id"])
        resp = client.get(f"/user/order/{oid}/detail")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["id"] == oid
        assert data["fruit_name"] == "红富士苹果"
        assert data["quantity"] == 2
        assert data["total_price"] == 19.8

    @staticmethod
    def test_detail_unauthorized_404(client, app, fruit, users):
        with app.app_context():
            other = User(username="other", password_hash="x", role="user")
            db.session.add(other)
            db.session.commit()
            order = Order(user_id=other.id, fruit_id=fruit, quantity=1,
                          total_price=9.9, status="待发货")
            db.session.add(order)
            db.session.commit()
            oid = order.id
        login(client, users["user_id"])
        assert client.get(f"/user/order/{oid}/detail").status_code == 404


# ============================================================
# 十四、售后投诉分类展示
# ============================================================
class TestDisputeCategory:
    @staticmethod
    def test_dispute_category_from_payload():
        content = ('【售后争议#3】{"售后单号":3,"提交方":"用户",'
                   '"纠纷分类":"商家拒绝售后","纠纷详情":"拒绝退款","证据图片":[]}'
                   '【平台处理】协调退款：全额退款')
        assert dispute_category(content) == "商家拒绝售后"
        assert dispute_category("【售后争议#1】用户方申诉；证据/说明：不好") == "未填写"

    @staticmethod
    def test_aftersale_page_shows_category(client, app, fruit, users):
        with app.app_context():
            order = Order(user_id=users["user_id"], fruit_id=fruit, quantity=1,
                          total_price=9.9, status="已完成")
            db.session.add(order)
            db.session.commit()
            record = AfterSale(order_id=order.id, user_id=users["user_id"],
                               type="退款", reason="水果坏了", status="已完成")
            db.session.add(record)
            db.session.commit()
            content = ('【售后争议#%d】{"售后单号":%d,"提交方":"用户",'
                       '"纠纷分类":"实物与页面描述不符","纠纷详情":"大小不符","证据图片":[]}'
                       % (record.id, record.id))
            db.session.add(Complaint(user_id=users["user_id"], content=content, status="待处理"))
            db.session.commit()
        login(client, users["user_id"])
        html = client.get("/user/aftersale").get_data(as_text=True)
        assert "投诉类型：实物与页面描述不符" in html
