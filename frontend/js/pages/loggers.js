/* 冷链跨段 · 记录仪绑箱 */
(function () {
  CS.bindPage({
    active: 'loggers',
    apiBase: '/api/loggers',
    preferredKeys: ['id', 'box_code', 'logger_no', 'status', 'bound_at', 'unbound_at', 'void_reason'],
    formMap: {},
  });

  function ensurePanel() {
    if (document.getElementById('bind-view-out')) return;
    const panel = document.createElement('section');
    panel.className = 'panel panel-secondary';
    panel.innerHTML =
      '<h2>复绑（废旧 → 新绑）</h2>' +
      '<form id="rebind-form" class="action-form" data-write-only>' +
      '<label>箱号<input name="box_code" type="text" required /></label>' +
      '<label>新记录仪号<input name="logger_no" type="text" required /></label>' +
      '<label>废止原因（可空）<input name="void_reason" type="text" /></label>' +
      '<button type="submit" data-write-only>提交复绑</button>' +
      '</form>' +
      '<p class="chain-note">同一事务内废止本箱旧有效仪并写入新仪；同一仪号不得双挂。</p>' +
      '<h2>绑箱详情（有效 / 废止）</h2>' +
      '<div class="cross-row">' +
      '<label>箱号<input id="bind-box" placeholder="例如 辽冷匣19" /></label>' +
      '<button type="button" id="btn-bind-view">读绑箱详情</button>' +
      '</div>' +
      '<pre id="bind-view-out" class="summary-box"></pre>';
    const main = document.querySelector('.main-col');
    const cross = main.querySelector('.panel-cross');
    main.insertBefore(panel, cross || null);
  }

  async function loadBindView(boxHint) {
    ensurePanel();
    const out = document.getElementById('bind-view-out');
    const box = (boxHint || document.getElementById('bind-box').value || '').trim();
    if (!box) {
      out.textContent = '请先填箱号';
      return;
    }
    try {
      const v = await CS.api('GET', `/api/loggers/box/${encodeURIComponent(box)}`);
      const active = v.active.length
        ? v.active.map((r) => `${r.logger_no}（绑于 ${r.bound_at}）`).join('；')
        : '无';
      const voided = v.voided.length
        ? v.voided
            .map((r) => `${r.logger_no}（${r.unbound_at || '—'} · ${r.void_reason || '无原因'}）`)
            .join('\n      ')
        : '无';
      out.textContent = `箱 ${box}\n有效：${active}\n废止：${voided}`;
    } catch (e) {
      out.textContent = String(e.message || e);
    }
  }

  CS.ready(async () => {
    ensurePanel();
    document.getElementById('btn-bind-view')?.addEventListener('click', () => loadBindView());

    document.getElementById('rebind-form')?.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      if (!CS.canWrite()) {
        CS.flash('观察员只读', true);
        return;
      }
      const form = ev.target;
      const body = Object.fromEntries(new FormData(form).entries());
      try {
        const out = await CS.api('POST', '/api/loggers/rebind', {
          box_code: body.box_code,
          logger_no: body.logger_no,
          void_reason: body.void_reason || undefined,
        });
        const old = (out.voided || []).map((r) => r.logger_no).join('、') || '无';
        CS.flash(`复绑成功：新仪 ${out.item.logger_no} 有效，旧仪 ${old} 已废止`);
        document.getElementById('bind-box').value = out.item.box_code;
        await loadBindView(out.item.box_code);
        document.getElementById('btn-refresh')?.click();
      } catch (e) {
        CS.flash(String(e.message || e), true);
      }
    });
  });
})();
