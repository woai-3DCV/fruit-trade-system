"""物流端（D 负责）内联视图。

对应 V2 2.2 / 5.6：
  - templates/ 只读，页面全部用 render_template_string 内联渲染，不新增/修改任何 .html；
  - 只"引用"共享的 static/style.css（不修改），沿用 .navbar/.card/.table/.btn/.badge 等类名；
  - 本文件内只补充预警横幅与 flash 弹窗所需的最小样式。
"""
from flask import render_template_string
from markupsafe import Markup

# ============================================================
# 布局：导航 + flash 实时弹窗 + 页面主体
# ============================================================
LAYOUT_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{{ page_title }} - 物流端</title>
  <link rel="stylesheet" href="{{ url_for('static', filename='style.css') }}">
  <style>
    .logi-toolbar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 14px; }
    .logi-toolbar input[type=text], .logi-toolbar select {
      padding: 8px 10px; border: 1px solid var(--border); border-radius: 4px; font-size: 14px;
    }
    .logi-empty { padding: 36px 0; text-align: center; color: var(--text-light); }
    .logi-alert { border-radius: 8px; padding: 14px 16px; margin-bottom: 20px; font-weight: bold; }
    .logi-alert-cold { background: #e6f4ff; color: #0958d9; border: 1px solid #91caff; }
    .logi-alert-hot  { background: #fff1f0; color: var(--danger); border: 1px solid #ffccc7; }
    .logi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 12px; }
    .logi-kv { font-size: 13px; }
    .logi-kv b { color: var(--text-light); font-weight: normal; margin-right: 6px; }
    .logi-inline-form { display: flex; flex-wrap: wrap; gap: 12px; align-items: flex-end; margin-bottom: 18px; }
    .logi-inline-form .form-group { margin-bottom: 0; min-width: 200px; }
    .logi-hint { color: var(--text-light); font-size: 12px; margin-top: 6px; }
    .logi-actions { display: flex; flex-wrap: wrap; gap: 10px; }
    /* flash 实时弹窗：右上角浮出，3.5 秒后自动淡出（预警不落库，只做页面提示） */
    .logi-toast-wrap { position: fixed; top: 70px; right: 20px; z-index: 9999;
                       display: flex; flex-direction: column; gap: 8px; }
    .logi-toast { min-width: 220px; max-width: 340px; padding: 12px 16px; border-radius: 8px;
                  color: #fff; box-shadow: 0 6px 18px rgba(0, 0, 0, .18);
                  animation: logi-toast-in .25s ease-out; }
    .logi-toast-success { background: var(--primary); }
    .logi-toast-error   { background: var(--danger); }
    .logi-toast-info    { background: #1677ff; }
    @keyframes logi-toast-in { from { opacity: 0; transform: translateY(-8px); } to { opacity: 1; transform: none; } }
  </style>
</head>
<body>
  <nav class="navbar">
    <div class="logo"><span class="emoji">🚚</span>水果交易智能管理系统 · 物流端</div>
    <div class="spacer"></div>
    <div class="nav-links">
      <a href="{{ url_for('logistics.home') }}" class="{{ 'active' if active == 'home' else '' }}">配送任务</a>
      <a href="{{ url_for('logistics.track') }}" class="{{ 'active' if active == 'track' else '' }}">物流追踪</a>
      <a href="{{ url_for('logistics.temperature') }}" class="{{ 'active' if active == 'temperature' else '' }}">冷链温控</a>
    </div>
    <div class="user-info">
      {{ session.get('nickname') or session.get('username') or '物流配送' }}
      <a href="/logout" class="logout-link" title="退出登录">退出</a>
    </div>
  </nav>

  {% with msgs = get_flashed_messages(with_categories=true) %}
    {% if msgs %}
    <div class="logi-toast-wrap" id="logi-toast-wrap">
      {% for category, message in msgs %}
      <div class="logi-toast logi-toast-{{ 'error' if category == 'error' else ('success' if category == 'success' else 'info') }}">{{ message }}</div>
      {% endfor %}
    </div>
    {% endif %}
  {% endwith %}

  <main class="container">{{ body }}</main>

  <script>
    (function () {
      var wrap = document.getElementById('logi-toast-wrap');
      if (!wrap) { return; }
      setTimeout(function () {
        wrap.style.transition = 'opacity .6s';
        wrap.style.opacity = '0';
        setTimeout(function () { wrap.remove(); }, 700);
      }, 3500);
    })();
  </script>
</body>
</html>
"""


# ============================================================
# 首页 / 配送任务列表（LF-01）
# ============================================================
HOME_BODY = """
<div class="card">
  <div class="card-title">📦 配送任务</div>
  <form method="get" action="{{ url_for('logistics.home') }}" class="logi-toolbar">
    <select name="status" aria-label="状态筛选">
      <option value="">全部状态</option>
      {% for s in status_options %}
      <option value="{{ s }}" {{ 'selected' if s == status_filter else '' }}>{{ s }}</option>
      {% endfor %}
    </select>
    <input type="text" name="kw" value="{{ keyword }}" maxlength="64" placeholder="搜索订单号 / 地址 / 配送员">
    <button class="btn btn-primary" type="submit">查询</button>
    <a class="btn btn-outline" href="{{ url_for('logistics.home') }}">重置</a>
  </form>

  <div class="logi-grid" style="margin-bottom:18px;">
    {% for name, count in counts %}
    <div class="logi-kv"><b>{{ name }}</b>{{ count }} 单</div>
    {% endfor %}
    <div class="logi-kv"><b>当前筛选</b>{{ tasks|length }} 单</div>
  </div>

  {% if tasks %}
  <table class="table">
    <thead>
      <tr><th>任务</th><th>订单号</th><th>收货地址</th><th>配送员</th><th>当前位置</th><th>状态</th><th>操作</th></tr>
    </thead>
    <tbody>
      {% for t in tasks %}
      <tr>
        <td>#{{ t.id }}</td>
        <td>{{ t.order_id }}</td>
        <td>{{ t.address }}</td>
        <td>{{ t.courier }}</td>
        <td>{{ t.location }}</td>
        <td>
          <span class="badge {{ t.badge }}">{{ t.status }}</span>
          {% if t.timeout %}<span class="badge badge-red">超时</span>{% endif %}
        </td>
        <td><a class="btn btn-outline" href="{{ url_for('logistics.task_detail', logistics_id=t.id) }}">查看详情</a></td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% else %}
  <div class="logi-empty">暂无配送任务</div>
  {% endif %}
  <p class="logi-hint">配送任务由商家发货时创建，物流端只做查询与更新，不新建任务记录。</p>
</div>
"""


# ============================================================
# 任务详情（LF-02 / LF-07）：订单信息 + 温度历史 + 实时预警
# ============================================================
DETAIL_BODY = """
{% if alert %}
<div class="logi-alert logi-alert-{{ alert.css }}">
  🚨 实时{{ alert.level }}：{{ alert.message }}
  <div class="logi-hint">该提示由最近一条温度记录实时计算得出，不写入数据库。</div>
</div>
{% endif %}

<div class="card">
  <div class="card-title">🚚 配送任务 #{{ task.id }}</div>
  <div class="logi-grid">
    <div class="logi-kv"><b>订单号</b>#{{ task.order_id }}</div>
    <div class="logi-kv"><b>配送状态</b><span class="badge {{ task.badge }}">{{ task.status }}</span></div>
    <div class="logi-kv"><b>订单状态</b>{{ task.order_status }}（只读核对）</div>
    <div class="logi-kv"><b>商品</b>{{ task.fruit }} × {{ task.quantity }}</div>
    <div class="logi-kv"><b>订单金额</b>{{ '￥%.2f'|format(task.total_price) if task.total_price is not none else '—' }}</div>
    <div class="logi-kv"><b>收货地址</b>{{ task.address }}</div>
    <div class="logi-kv"><b>配送员</b>{{ task.courier }}</div>
    <div class="logi-kv"><b>当前位置</b>{{ task.location }}</div>
    <div class="logi-kv"><b>下单时间</b>{{ task.created_at.strftime('%Y-%m-%d %H:%M') if task.created_at else '—' }}</div>
    <div class="logi-kv"><b>最近温度</b>
      {% if latest %}{{ '%.1f'|format(latest.temperature) }} ℃{% else %}暂无记录{% endif %}
    </div>
  </div>
  {% if task.readonly %}
  <p class="logi-hint">该任务已完成，页面为只读：不允许再接单、更新位置或录入温度。</p>
  {% endif %}
</div>

<div class="card">
  <div class="card-title">🛠️ 配送操作</div>

  {% if task.can_start %}
  <form method="post" action="{{ url_for('logistics.start_shipping', logistics_id=task.id) }}" class="logi-actions" style="margin-bottom:18px;">
    <button class="btn btn-primary" type="submit">接单并开始运输（待发货 → 运输中）</button>
  </form>
  {% endif %}

  {% if task.readonly %}
  <p class="logi-hint">当前状态为「{{ task.status }}」，所有写操作已禁用（终态只读）。</p>
  {% else %}
  <form method="post" action="{{ url_for('logistics.update_location', logistics_id=task.id) }}" class="logi-inline-form">
    <div class="form-group">
      <label for="courier">配送员</label>
      <input id="courier" type="text" name="courier" value="{{ task.courier_raw }}" maxlength="64" required placeholder="例如：张三">
    </div>
    <div class="form-group">
      <label for="location">当前位置</label>
      <input id="location" type="text" name="current_location" value="{{ task.location_raw }}" maxlength="128" required placeholder="例如：杭州市余杭区仓前街道">
    </div>
    <button class="btn btn-primary" type="submit">更新配送信息</button>
  </form>

  <form method="post" action="{{ url_for('logistics.add_temperature', logistics_id=task.id) }}" class="logi-inline-form">
    <div class="form-group">
      <label for="temperature">车厢温度（℃）</label>
      <input id="temperature" type="number" name="temperature" step="0.1" min="-30" max="50" required placeholder="例如：4.2">
    </div>
    <button class="btn btn-outline" type="submit">录入温度</button>
  </form>
  <p class="logi-hint">录入保护范围 -30~50℃；业务预警阈值 0~8℃（课程演示规则，手工模拟录入，非真实传感器）。</p>
  {% endif %}

  {% if task.can_complete %}
  <form method="post" action="{{ url_for('logistics.complete_delivery', logistics_id=task.id) }}" style="margin-top:18px;"
        onsubmit="return confirm('确认该任务已送达并标记为已完成？完成后任务只读。');">
    <button class="btn btn-danger" type="submit">完成配送（运输中 → 已完成）</button>
  </form>
  {% endif %}
</div>

<div class="card">
  <div class="card-title">🌡️ 温度历史（共 {{ logs|length }} 条）</div>
  {% if logs %}
  <table class="table">
    <thead><tr><th>记录时间</th><th>温度</th><th>是否越限</th></tr></thead>
    <tbody>
      {% for log in logs %}
      <tr>
        <td>{{ log.record_time.strftime('%Y-%m-%d %H:%M:%S') if log.record_time else '—' }}</td>
        <td>{{ '%.1f'|format(log.temperature) if log.temperature is not none else '—' }} ℃</td>
        <td>
          {% if log.alert %}<span class="badge badge-red">{{ log.alert.level }}</span>
          {% else %}<span class="badge badge-green">正常</span>{% endif %}
        </td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% else %}
  <div class="logi-empty">暂无温度记录</div>
  {% endif %}
  <p class="logi-hint">位置只保留最新值（current_location），无轨迹时间线；温度预警按最近一条记录实时计算，不落库、不新增表。</p>
</div>

<p><a class="btn btn-outline" href="{{ url_for('logistics.home') }}">返回任务列表</a></p>
"""


# ============================================================
# 物流追踪总览（GET /logistics/track）
# ============================================================
TRACK_BODY = """
<div class="card">
  <div class="card-title">🗺️ 物流追踪总览</div>
  {% if rows %}
  <table class="table">
    <thead>
      <tr><th>任务</th><th>订单号</th><th>收货地址</th><th>配送员</th><th>当前位置</th><th>状态</th><th>下单时间</th><th>近似运输时长</th></tr>
    </thead>
    <tbody>
      {% for t in rows %}
      <tr>
        <td><a href="{{ url_for('logistics.task_detail', logistics_id=t.id) }}">#{{ t.id }}</a></td>
        <td>{{ t.order_id }}</td>
        <td>{{ t.address }}</td>
        <td>{{ t.courier }}</td>
        <td>{{ t.location }}</td>
        <td><span class="badge {{ t.badge }}">{{ t.status }}</span></td>
        <td>{{ t.created_at.strftime('%Y-%m-%d %H:%M') if t.created_at else '—' }}</td>
        <td>
          {% if t.transport_hours is not none %}
            {{ t.transport_hours }} 小时
            {% if t.timeout %}<span class="badge badge-red">超时</span>{% endif %}
          {% else %}—{% endif %}
        </td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% else %}
  <div class="logi-empty">暂无配送任务</div>
  {% endif %}
  <p class="logi-hint">受限说明：不新增轨迹表，只展示最新 current_location；运输时长用订单创建时间近似（模拟规则，48 小时为演示阈值）。</p>
</div>
"""


# ============================================================
# 冷链温控总览（GET /logistics/temperature）
# ============================================================
TEMPERATURE_BODY = """
<div class="card">
  <div class="card-title">🌡️ 冷链温控总览</div>
  <div class="logi-grid" style="margin-bottom:18px;">
    <div class="logi-kv"><b>任务总数</b>{{ rows|length }} 单</div>
    <div class="logi-kv"><b>有温度记录</b>{{ rows|selectattr('temperature', 'ne', none)|list|length }} 单</div>
    <div class="logi-kv"><b>当前越限</b>{{ rows|selectattr('alert', 'ne', none)|list|length }} 单</div>
  </div>
  {% if rows %}
  <table class="table">
    <thead>
      <tr><th>任务</th><th>订单号</th><th>当前位置</th><th>配送状态</th><th>最近温度</th><th>记录时间</th><th>实时预警</th></tr>
    </thead>
    <tbody>
      {% for t in rows %}
      <tr>
        <td><a href="{{ url_for('logistics.task_detail', logistics_id=t.id) }}">#{{ t.id }}</a></td>
        <td>{{ t.order_id }}</td>
        <td>{{ t.location }}</td>
        <td><span class="badge {{ t.badge }}">{{ t.status }}</span></td>
        <td>{% if t.temperature is not none %}{{ '%.1f'|format(t.temperature) }} ℃{% else %}—{% endif %}</td>
        <td>{{ t.record_time.strftime('%Y-%m-%d %H:%M:%S') if t.record_time else '—' }}</td>
        <td>
          {% if t.alert %}<span class="badge badge-red">{{ t.alert.level }}</span>
          {% elif t.temperature is not none %}<span class="badge badge-green">正常</span>
          {% else %}<span class="badge badge-gray">无记录</span>{% endif %}
        </td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% else %}
  <div class="logi-empty">暂无配送任务</div>
  {% endif %}
  <p class="logi-hint">预警阈值为 0~8℃（课程演示规则）；预警只在渲染时按最近一条温度计算，不写入数据库、不新增表。</p>
</div>
"""


def render_page(page_title, body_template, active="", **context):
    """内联渲染：先渲染页面主体片段，再套用统一布局（不涉及 templates 目录）。"""
    body = render_template_string(body_template, **context)
    return render_template_string(
        LAYOUT_HTML, page_title=page_title, active=active, body=Markup(body)
    )
