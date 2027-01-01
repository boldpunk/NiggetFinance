// Экраны: касса, операции, объекты, отчёты. Каждый экран — функция (root, data, ctx).
import { h, icon, seg, photoUrl, money, minus, plus, signed, pairs, isZero, isNeg, abs, num, niceDay, longDate, dayMonth, weekday, shortDate, SIGN } from "./core.js";

const CUR = { USD: "Доллары", UZS: "Сумы" };
const curName = c => h("span.cur", { class: c, style: "display:inline-flex;align-items:center;gap:8px" }, h("span.tag"), CUR[c]);
export const empty = (text, btn) => h("div.empty", null, text, btn && h("div", null, btn));

// ---------------------------------------------------------------- строка операции

function amounts(t) {
  if (t.type === "transfer") {
    const o = t.items.find(i => i.dir === "out"), n = t.items.find(i => i.dir === "in");
    const same = o && n && o.currency === n.currency;
    return h("span.mono", null, o && h("span", null, money(o.amount, o.currency)), !same && n && h("span.muted", null, "→ " + money(n.amount, n.currency)));
  }
  const inc = t.type === "income";
  return h("span.mono", { class: inc ? "credit" : "debit" }, t.items.map(i => h("span", null, (inc ? plus : minus)(i.amount, i.currency))));
}
export function opRow(t, ctx, withDate) {
  const sub = [withDate && niceDay(t.date, ctx.start.today), t.object, t.note, t.who !== t.category && t.type === "income" && t.category].filter(Boolean).join(" · ");
  return h("button.op", { class: t.status === "cancelled" ? "off" : "", onclick: () => ctx.open("tx", t.id) },
    h("span", null, h("b", null, t.who || "Операция"), sub && h("i", null, sub)), amounts(t));
}
export function opsByDay(items, ctx) {
  const out = []; let day = null, box;
  for (const t of items) {
    if (t.date !== day) { day = t.date; box = h("div.sheet"); out.push(box); box.append(h("div.day", null, niceDay(day, ctx.start.today), h("span.muted", null, weekday(day)))); }
    box.append(opRow(t, ctx));
  }
  return out;
}

const line = (label, value, cls = "") => h("div.line", { class: cls }, h("span", null, label), h("span.mono", null, value));

// ---------------------------------------------------------------- касса

const filled = b => b.accounts.filter(a => !isZero(a.amount));
export function home(root, d, ctx) {
  const st = d.day.status, w = ctx.start.me.write;
  const status = { open: "Открыта", closed: "Закрыта", none: "Не открыта" }[st];
  root.append(h("div.head", null, h("div", null, h("h1", null, "Касса"), h("p", null, `${dayMonth(d.day.date)}, ${weekday(d.day.date)}`)), h("span.pill", { class: st === "open" ? "on" : "" }, status)));
  if (st === "none" && w) root.append(d.day.first
    ? h("div.note", null, icon("warn"), h("span", null, "Первый день учёта. Начальные остатки введите в чате с ботом: «Открыть кассу»."))
    : h("button.btn.primary", { style: "width:100%;margin-bottom:12px", onclick: () => ctx.act("day/open", {}, "Касса открыта") }, "Открыть кассу на сегодня"));
  for (const n of d.notes) root.append(h("button.note", { onclick: () => ctx.go(n.to) }, icon(n.kind === "debt" ? "clock" : "warn"), h("span", null, n.text)));

  for (const b of d.balances) {
    const text = money(b.total, b.currency);
    root.append(h("div.sheet", null,
      h("div.bal", null, curName(b.currency), h("span.mono.big", { class: [isNeg(b.total) && "debit", text.length > 17 ? "xlong" : text.length > 13 && "long"].filter(Boolean).join(" ") }, text)),
      filled(b).length > 1 && filled(b).map(a => line(a.name, money(a.amount, b.currency), "small muted")),
      (!isZero(b.income) || !isZero(b.expense)) && h("div.line.small", null, h("span.muted", null, "Сегодня"),
        h("span.mono", null, !isZero(b.income) && h("span.credit", null, plus(b.income, b.currency)), !isZero(b.income) && !isZero(b.expense) && "  ",
          !isZero(b.expense) && h("span.debit", null, minus(b.expense, b.currency))))));
  }
  root.append(h("h2", null, "Последние операции"));
  root.append(d.last.length ? h("div.sheet", null, d.last.map(t => opRow(t, ctx, true)))
    : h("div.sheet", null, empty("Операций ещё нет. Первая появится здесь сразу после записи.")));
  if (d.last.length) root.append(h("button.link", { onclick: () => ctx.tab("list") }, "Все операции"));
  if (st === "open" && w) root.append(h("div.btns", null, h("button.btn", { onclick: () => ctx.open("close") }, "Закрыть день")));
}

export function closeDay(root, d, ctx) {
  root.append(h("h1", null, "Закрыть день"), h("p.muted", { style: "margin:6px 0 4px" }, "Пересчитайте деньги и впишите факт. Если всё сходится, оставьте поля пустыми."));
  const fields = new Map();
  for (const b of d.balances) for (const a of b.accounts) {
    const id = "acc" + a.id;
    const input = h("input.input.mono", { id, inputmode: "decimal", placeholder: num(a.amount), autocomplete: "off", style: "text-align:right" });
    fields.set(a.id, input);
    root.append(h("div.field", null, h("label", { for: id }, `${a.name}, ${SIGN[b.currency]}`), h("p.muted.small", { style: "margin-bottom:6px" }, "По учёту " + money(a.amount, b.currency)), input));
  }
  ctx.action("Закрыть день", () => {
    const actual = {};
    for (const [id, i] of fields) {
      const v = i.value.replace(/\s/g, "").replace(",", ".");
      if (!v) continue;
      if (!/^\d{1,15}(\.\d{1,2})?$/.test(v)) { i.focus(); return ctx.toast("Проверьте сумму: только число"); }
      actual[id] = v;
    }
    return ctx.act("day/close", { actual }, "День закрыт", true);
  });
}

// ---------------------------------------------------------------- операция

export function txView(root, t, ctx) {
  const name = { expense: "Расход", income: "Приход", transfer: "Перевод" }[t.type];
  root.append(h("div.head", null, h("div", null, h("h1", null, `${name} #${t.id}`), h("p", null, `${longDate(t.date)}, ${weekday(t.date)}`)),
    t.status === "cancelled" && h("span.pill", null, "Отменена")));
  const items = t.items.map(i => h("div.line", null, h("span", null, i.account), h("span.mono", { class: i.dir === "in" ? "credit" : "debit" }, (i.dir === "in" ? plus : minus)(i.amount, i.currency))));
  const row = (l, v) => v && h("div.line", null, h("span.muted", null, l), h("span", { style: "text-align:right;overflow-wrap:anywhere" }, v));
  root.append(h("div.sheet", null, items), h("div.sheet", null,
    t.type !== "transfer" && row(t.type === "income" ? "Откуда" : "Кому", t.who), t.category !== t.who && row("Категория", t.category), row("Объект", t.object),
    row("Примечание", t.note), row("Курс", t.rate && num(t.rate)), t.raw && t.type !== "transfer" && row("Как написали", t.raw)));
  const write = ctx.start.me.write && t.status === "active";
  if (t.photos.length || write) root.append(h("div.thumbs", { style: "margin-top:12px" }, t.photos.map((id, n) => {
    const path = `tx/${t.id}/photo/${id}`, b = h("button.thumb", { "aria-label": `Открыть фото ${n + 1}`, onclick: () => ctx.open("photo", path) });
    photoUrl(path).then(src => b.append(h("img", { src, alt: "" }))).catch(() => b.append(icon("warn")));
    return b;
  }), write && h("button.thumb.add", { onclick: () => ctx.addPhoto(t) }, icon("camera"), "Добавить фото")));
  if (t.files) root.append(h("button.link", { onclick: () => ctx.act(`tx/${t.id}/files`, {}, "Файлы отправлены в чат с ботом", false, true) }, `Прислать файлы в чат (${t.files})`));
  if (ctx.start.me.write) {
    const active = t.status === "active", box = h("div.btns");
    if (t.can_edit) box.append(h("button.btn", { onclick: () => ctx.edit(t) }, "Изменить"));
    box.append(h("button.btn", { onclick: () => ctx.repeat(t) }, "Повторить"));
    if (t.can_edit) box.append(h("button.btn.danger", { onclick: e => {
      if (t.undo) return ctx.act(`tx/${t.id}/cancel`, {}, `Операция #${t.id} отменена`, true);
      e.currentTarget.hidden = true; form.hidden = false; reason.focus();
    } }, "Отменить"));
    const reason = h("input.input", { id: "reason", placeholder: "Например: записали дважды", maxlength: 300 });
    const form = h("form.field", { hidden: true, onsubmit: e => { e.preventDefault(); if (!reason.value.trim()) return ctx.toast("Укажите причину отмены");
      ctx.act(`tx/${t.id}/cancel`, { reason: reason.value }, `Операция #${t.id} отменена`, true); } },
      h("label", { for: "reason" }, "Причина отмены"), reason, h("div.btns", null, h("button.btn.danger", { onclick: () => form.requestSubmit() }, "Отменить операцию")));
    root.append(box, form);
    if (active && !t.can_edit && t.why) root.append(h("p.muted.small", { style: "margin-top:12px" }, t.why));
  }
  if (t.history.length) root.append(h("h2", null, "История"), h("div.sheet", null, t.history.map(x => h("div.line", null,
    h("span", null, `${x.action} · ${x.who}`, x.reason && h("span.muted.small", { style: "display:block" }, x.reason)), h("span.muted.small", { style: "flex:none" }, x.at)))));
}

// ---------------------------------------------------------------- объекты

const debtText = f => pairs(Object.fromEntries(Object.entries(f.money).map(([c, m]) => [c, isNeg(m.debt || "") ? "0" : m.debt]))).map(([c, v]) => money(v, c)).join(" + ");
export function objects(root, d, ctx) {
  if (!d.items.length) return root.append(h("div.sheet", null, empty(ctx.state.objects === "closed" ? "Закрытых объектов нет." : "Объектов пока нет. Укажите объект при записи операции, и он появится здесь.")));
  root.append(h("div.sheet", null, d.items.map(f => {
    const debt = debtText(f);
    return h("button.op", { onclick: () => ctx.open("object", f.id) },
      h("span", null, h("b", null, f.name), f.client && h("i", null, f.client),
        debt && h("i.wrap", { class: f.overdue ? "debit" : "" }, `Долг клиента ${debt}` + (f.due ? `, ${f.overdue ? "срок был" : "срок"} ${shortDate(f.due)}` : ""))),
      h("span.mono", null, Object.entries(f.money).map(([c, m]) => h("span", { class: isNeg(m.margin) ? "debit" : "" }, money(m.margin, c)))));
  })), h("p.muted.small", { style: "margin-top:8px" }, "Справа: получено минус расходы, по каждой валюте отдельно."));
}
export function objectView(root, f, ctx) {
  root.append(h("div.head", null, h("div", null, h("h1", null, f.name), f.client && h("p", null, f.client, f.phone && [" · ", h("a", { href: "tel:" + f.phone.replace(/[^\d+]/g, "") }, f.phone)])),
    f.status === "closed" && h("span.pill", null, "Закрыт")));
  const cs = Object.entries(f.money);
  if (!cs.length) root.append(h("div.sheet", null, empty("По объекту ещё нет операций.")));
  for (const [c, m] of cs) root.append(h("div.sheet", null, h("div.day", null, curName(c)),
    line("Получено", plus(m.income, c)), f.groups.filter(g => !isZero(g.money[c])).map(g => line(g.name, minus(g.money[c], c))),
    h("div.line.total", null, h("b", null, "Осталось"), h("span.mono", { class: isNeg(m.margin) ? "debit" : "" }, money(m.margin, c))),
    m.debt != null && [line("Договор", money(m.contract, c)), line(isNeg(m.debt) ? "Переплата клиента" : "Долг клиента", money(abs(m.debt), c), f.overdue && !isNeg(m.debt) ? "debit" : "")]));
  if (f.due) root.append(h("p.muted.small", { style: "margin-top:8px" }, "Срок оплаты: " + longDate(f.due)));
  if (ctx.start.me.write && f.status === "active") root.append(h("div.btns", null,
    h("button.btn", { onclick: () => ctx.compose({ object: f.name }) }, "Записать расход"),
    h("button.btn", { onclick: () => ctx.compose({ object: f.name, type: "income", category_id: ctx.start.categories.find(c => c.group === "income" && c.name.toLowerCase() === "оплата клиента")?.id ?? null }) }, "Оплата клиента")));
  if (f.tx.length) root.append(h("h2", null, "Операции"), h("div.sheet", null, f.tx.map(t => opRow({ ...t, object: "" }, ctx, true))));
}

// ---------------------------------------------------------------- отчёты

function chart(d, c) {
  const bars = d.bars.map(b => ({ date: b.date, v: Number(b[c]), s: b[c] })), max = Math.max(...bars.map(b => b.v));
  if (!(max > 0) || bars.length < 2) return null;
  const NS = "http://www.w3.org/2000/svg", W = 600, H = 150, step = W / bars.length, bw = Math.min(24, step - 2);
  const el = (n, a) => { const e = document.createElementNS(NS, n); for (const [k, v] of Object.entries(a)) e.setAttribute(k, v); return e; };
  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", role: "img", "aria-label": "Расходы по датам" });
  const span = b => d.mode === "day" ? dayMonth(b.date) : d.mode === "week" ? "Неделя с " + dayMonth(b.date) : longDate(b.date).replace(/^\d+ /, "с " + +b.date.slice(8) + " ");
  const peak = bars.reduce((a, b) => (b.v > a.v ? b : a));
  const label = h("span.muted"), value = h("b.mono");
  const marks = [];
  const pick = i => {
    const b = i < 0 ? peak : bars[i];
    label.textContent = (i < 0 ? "Больше всего: " : "") + span(b); value.textContent = minus(b.s, c);
    marks.forEach((m, j) => m.classList.toggle("dim", i >= 0 && j !== i));
  };
  svg.append(el("line", { x1: 0, x2: W, y1: H, y2: H, "vector-effect": "non-scaling-stroke" }));
  bars.forEach((b, i) => {
    const hh = b.v ? Math.max(2, b.v / max * (H - 4)) : 0, x = i * step + (step - bw) / 2;
    const m = el("rect", { class: "bar", x, y: H - hh, width: bw, height: hh }); marks.push(m);
    const hit = el("rect", { class: "hit", x: i * step, y: 0, width: step, height: H });
    hit.addEventListener("pointerenter", () => pick(i)); hit.addEventListener("click", () => pick(i));
    svg.append(m, hit);
  });
  svg.addEventListener("pointerleave", () => pick(-1));
  pick(-1);
  return h("div.sheet.chart", { class: c }, h("div.readout", null, label, value), svg,
    h("div.axis", null, h("span", null, shortDate(bars[0].date)), h("span", null, shortDate(bars.at(-1).date))));
}
function hbars(rows, c, sign) {
  const list = rows.filter(r => !isZero(r.money[c])).sort((a, b) => Number(b.money[c]) - Number(a.money[c]));
  if (!list.length) return null;
  const max = Number(list[0].money[c]);
  return h("div.sheet", { class: c }, list.map(r => h("div.hbar", null, h("div", null, h("span", null, r.name), h("span.mono", null, sign(r.money[c], c))),
    h("div.track", null, h("i", { style: `width:${(Number(r.money[c]) / max * 100).toFixed(1)}%` })))));
}
export function summary(root, d, ctx) {
  root.append(h("p.muted", { style: "margin:12px 0" }, d.from === d.to ? longDate(d.from) : `${longDate(d.from)} — ${longDate(d.to)}`));
  for (const s of d.summary) root.append(h("div.sheet", null, h("div.day", null, curName(s.currency)),
    line("Было", money(s.opening, s.currency)), line("Пришло", plus(s.income, s.currency)), line("Ушло", minus(s.expense, s.currency)),
    !isZero(s.transfer) && line("Обмен валюты", signed(s.transfer, s.currency, isNeg(s.transfer) ? "\u2212" : "+")),
    !isZero(s.adjustment) && line("Корректировки", signed(s.adjustment, s.currency, isNeg(s.adjustment) ? "\u2212" : "+")),
    h("div.line.total", null, h("b", null, "Стало"), h("span.mono", { class: isNeg(s.closing) ? "debit" : "" }, money(s.closing, s.currency)))));
  const all = [...d.categories, ...d.income];
  const curs = ["USD", "UZS"].filter(c => all.some(r => !isZero(r.money[c])));
  root.append(h("div.btns", null, h("button.btn", { onclick: () => ctx.sendReport("pdf") }, "PDF в чат"), h("button.btn", { onclick: () => ctx.sendReport("xlsx") }, "Excel в чат")));
  if (!curs.length) return root.append(h("div.sheet", { style: "margin-top:16px" }, empty("За этот период операций нет.")));
  const c = curs.includes(ctx.state.cur) ? ctx.state.cur : curs[0];
  root.append(h("div.head", { style: "margin:28px 0 8px;align-items:center" }, h("h2", { style: "margin:0" }, "Расходы"),
    curs.length > 1 && seg([["USD", "$"], ["UZS", "сум"]], c, v => { ctx.state.cur = v; ctx.redraw(); }, "small-seg")));
  const block = (title, el) => el && root.append(title && h("h2", null, title), el);
  block("", chart(d, c) || (!d.categories.some(r => !isZero(r.money[c])) && h("div.sheet", null, empty("В этой валюте расходов не было."))));
  block("На что ушло", hbars(d.categories, c, minus));
  block("Кому заплатили", hbars(d.people, c, minus));
  block("Откуда пришло", hbars(d.income, c, plus));
}
export function payrollView(root, d, ctx) {
  root.append(h("div", { style: "margin:12px 0" }, seg([["now", "Этот месяц"], ["prev", "Прошлый"]], ctx.state.month, v => { ctx.state.month = v; ctx.reload(); })));
  if (!d.rows.length) return root.append(h("div.sheet", null, empty("Нет ни окладов, ни выплат. Оклад задаётся в чате с ботом: Сотрудники, имя, «Оклад».")));
  const by = (c, m) => m.salary == null ? "выдано " + money(m.paid, c) : isZero(m.left) ? "выплачено полностью" : isNeg(m.left) ? "переплата " + money(abs(m.left), c) : `выдано ${money(m.paid, c)} из ${money(m.salary, c)}`;
  root.append(h("div.sheet", null, h("div.day", null, h("span", null, "Зарплата, " + d.month), h("span.muted", null, "осталось")), d.rows.map(r => {
    const due = Object.entries(r.money).filter(([, m]) => m.salary != null && !isNeg(m.left) && !isZero(m.left));
    const can = due.length && d.current && r.active && ctx.start.me.write;
    return h(can ? "button.op" : "div.op", { onclick: can ? () => ctx.compose({ person: { kind: "employee", id: r.id, name: r.name },
      items: due.map(([c, m]) => ({ amount: m.left.replace(/\.0+$/, ""), currency: c, account_id: null })) }) : null },
      h("span", null, h("b", null, r.name), h("i.wrap", null, Object.entries(r.money).map(([c, m]) => by(c, m)).join("; "))),
      h("span.mono", null, due.map(([c, m]) => h("span", null, money(m.left, c)))));
  })));
  for (const [c, t] of Object.entries(d.total)) root.append(h("div.sheet", null, h("div.day", null, curName(c)), line("Оклады", money(t.salary, c)), line("Выплачено", minus(t.paid, c)),
    h("div.line.total", null, h("b", null, "Осталось выплатить"), h("span.mono", null, money(t.left, c)))));
  if (d.current && ctx.start.me.write) root.append(h("p.muted.small", { style: "margin-top:8px" }, "Нажмите на сотрудника, чтобы записать выплату остатка."));
}
export function debtsView(root, d, ctx) {
  root.append(h("h2", { style: "margin-top:20px" }, "Клиенты должны нам"));
  root.append(d.clients.length ? h("div.sheet", null, d.clients.map(f => h("button.op", { onclick: () => ctx.open("object", f.id) },
    h("span", null, h("b", null, f.client || f.name), h("i.wrap", { class: f.overdue ? "debit" : "" }, [f.client && f.name, f.due ? (f.overdue ? "срок был " : "срок ") + dayMonth(f.due) : "срок не указан"].filter(Boolean).join(" · "))),
    h("span.mono", null, debtText(f).split(" + ").map(x => h("span", null, x)))))) : h("div.sheet", null, empty("Клиенты ничего не должны. Долг появляется, когда у объекта указана сумма договора.")));
  root.append(h("h2", null, "Мы должны партнёрам"));
  root.append(d.partners.length ? h("div.sheet", null, d.partners.map(p => h("button.op", { onclick: () => ctx.start.me.write && ctx.compose({ person: { kind: "partner", id: p.id, name: p.name } }) },
    h("span", null, h("b", null, p.name)), h("span.mono", null, money(p.left, p.currency))))) : h("div.sheet", null, empty("Долгов партнёрам нет.")));
  root.append(h("h2", null, "Деньги под отчётом"));
  root.append(d.holders.length ? h("div.sheet", null, d.holders.map(x => h("div.op", null, h("span", null, h("b", null, x.name)), h("span.mono", null, Object.entries(x.money).map(([c, v]) => h("span", { class: isNeg(v) ? "debit" : "" }, money(v, c))))))) : h("div.sheet", null, empty("Ни у кого нет денег под отчётом.")));
}
export function forecastView(root, d, ctx) {
  root.append(h("p.muted", { style: "margin:12px 0" }, `Остаток на ${longDate(d.to)}, если всё пойдёт по плану: регулярные платежи и сроки оплат клиентов.`));
  for (const x of d.currencies) {
    const c = x.currency;
    root.append(h("div.sheet", null, h("div.day", null, curName(c)), line("Сейчас", money(x.now, c)), !isZero(x.out) && line("Регулярные платежи", minus(x.out, c)), !isZero(x.in) && line("Оплаты клиентов", plus(x.in, c)),
      h("div.line.total", null, h("b", null, "Будет"), h("span.mono", { class: isNeg(x.end) ? "debit" : "" }, money(x.end, c)))));
    if (isNeg(x.low)) root.append(h("div.note", { style: "margin-top:8px" }, icon("warn"), h("span", null, `${longDate(x.low_date)} не хватит ${money(abs(x.low), c)}. Перенесите платёж или заберите оплату раньше.`)));
  }
  root.append(h("h2", null, "По датам"), d.events.length ? h("div.sheet", null, d.events.map(e => h("div.line", null, h("span", null, h("span.muted", null, shortDate(e.date) + "  "), e.title),
    h("span.mono", { class: isNeg(e.amount) ? "debit" : "credit" }, isNeg(e.amount) ? money(e.amount, e.currency) : plus(e.amount, e.currency)))))
    : h("div.sheet", null, empty("Нет регулярных платежей и сроков оплаты. Добавьте их в чате с ботом: Настройки, «Регулярные платежи».")));
  if (d.outside.length) root.append(h("h2", null, "Не вошло в прогноз"), h("div.sheet", null, d.outside.map(o => h("div.line", null, h("span", null, o.name), h("span.mono", { style: "text-align:right" }, pairs(o.money).map(([c, v]) => h("span", { style: "display:block" }, money(v, c))))))));
}
