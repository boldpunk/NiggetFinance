// Навигация: вкладки, стопка открытых экранов, форма записи.
import { api, h, icon, seg, initTheme, haptic, backButton, setAction, guardClose, pickPhoto, shrink, photoUrl } from "./core.js";
import * as S from "./screens.js";
import { renderForm, blank, isDirty, parsed, trim } from "./form.js";

initTheme();
const root = document.getElementById("screen"), tabs = document.getElementById("tabs"), toastBox = document.getElementById("toast");
let start = null, tab = "home", stack = [], seq = 0, draft = null;
const cache = new Map();
const state = { q: "", type: "", period: "month", from: "", to: "", objects: "active", report: "summary", rperiod: "month", rfrom: "", rto: "", cur: "", month: "now", scroll: {} };

// ---------------------------------------------------------------- сообщения

let toastTimer;
function toast(text, label, fn) {
  clearTimeout(toastTimer);
  toastBox.replaceChildren(h("div", null, h("span", null, text), label && h("button", { onclick: () => { toastBox.replaceChildren(); fn(); } }, label)));
  toastTimer = setTimeout(() => toastBox.replaceChildren(), label ? 8000 : 4000);
}
function failure(e, retry) {
  setAction(null);
  root.replaceChildren(h("div.empty", { role: "alert" }, h("h1", { style: "margin-bottom:8px;color:var(--ink)" }, e.status === 403 ? "Нет доступа" : "Не получилось открыть"), e.message,
    ![401, 403].includes(e.status) && h("div", null, h("button.btn", { onclick: retry }, "Повторить"))));
}
const fail = e => toast(e.message);

// ---------------------------------------------------------------- общие действия экранов

const ctx = {
  state, toast: t => toast(t), action: setAction,
  get start() { return start; },
  open: (name, id) => { haptic.tap(); push({ name, id }); },
  tab: name => setTab(name),
  go(to) {
    const [name, id] = String(to).split("/");
    if (["tx", "object"].includes(name) && /^\d+$/.test(id || "")) return push({ name, id });
    if (["forecast", "debts", "payroll", "summary"].includes(name)) { state.report = name; return setTab("report"); }
    if (name === "new") return ctx.compose();
    if (["home", "list", "objects", "report"].includes(name)) setTab(name);
  },
  compose(patch) {
    if (!start.me.write) return;
    if (patch || !draft) draft = blank(start, structuredClone(patch || {}));
    push({ name: "form", form: draft });
  },
  edit(t) { push({ name: "form", form: blank(start, fromTx(t, { id: t.id, version: t.version, date: t.date, accrual_id: t.accrual_id })) }); },
  repeat(t) { ctx.compose(fromTx(t, {})); },
  async act(path, body, message, back, quiet) {
    if (ctx.busy) return;
    ctx.busy = true;
    try { await api(path, body); haptic.ok(); if (!quiet) { cache.clear(); back ? pop() : show(); } toast(message); refreshStart(); }
    catch (e) { haptic.fail(); fail(e); } finally { ctx.busy = false; }
  },
  async addPhoto(t) {
    const file = await pickPhoto();
    toast("Загружаю фото…");
    try { await api(`tx/${t.id}/photo`, await shrink(file)); haptic.ok(); cache.clear(); if (stack.at(-1)?.name !== "form") show(); toast("Фото приложено к операции"); }
    catch (e) { haptic.fail(); fail(e); }
  },
  sendReport: f => ctx.act(`report/send?format=${f}&${period("r")}`, {}, "Готовлю файл, он придёт в чат с ботом", false, true),
  redraw: () => show(true), reload: () => show(),
};
const fromTx = (t, extra) => t.type === "transfer" ? transferTx(t, extra) : ({
  type: t.type, person: t.person, category_id: t.person && t.type === "expense" ? (extra.id ? t.category_id : null) : t.category_id, category_name: t.category, object: t.object, note: t.note,
  items: t.items.map(i => ({ amount: i.amount.replace(/\.0+$/, ""), currency: i.currency, account_id: extra.id || start.accounts.some(a => a.id === i.account_id) ? i.account_id : null, account: extra.id ? i.account : undefined })), ...extra,
});
function transferTx(t, extra) {
  const o = t.items.find(i => i.dir === "out"), n = t.items.find(i => i.dir === "in"), ok = i => extra.id || start.accounts.some(a => a.id === i.account_id) ? i.account_id : null;
  return { type: "transfer", note: t.note, items: [{ amount: trim(o.amount), currency: o.currency, account_id: null }], from_id: ok(o), to_id: ok(n),
    to_amount: trim(n.amount), rate: t.rate ? trim(t.rate) : "", extra: extra.id ? [o, n].map(i => ({ id: i.account_id, name: i.account, currency: i.currency })) : [], ...extra };
}
const refreshStart = () => api("start").then(r => { start = r; }).catch(() => {});

// ---------------------------------------------------------------- загрузка: сразу старое, следом свежее

async function load(path, draw, box = root, cachedOnly = false) {
  const my = ++seq, old = cache.get(path);
  if (old) draw(old); else box.replaceChildren(...[1, 2, 3].map(() => h("div.skel")));
  if (cachedOnly && old) return;
  try {
    const data = await api(path);
    const same = old && JSON.stringify(old) === JSON.stringify(data);
    cache.set(path, data);
    if (my === seq && !same) draw(data);
  } catch (e) { if (my === seq) { if (old && e.status === 0) fail(e); else failure(e, () => show()); } }
}
const into = (fn, box = root, before) => d => { const y = scrollY; box.replaceChildren(); before?.(); fn(box, d, ctx); if (y) scrollTo(0, y); };

// ---------------------------------------------------------------- вкладки

const LABEL = { home: ["cash", "Касса"], list: ["list", "Операции"], add: ["plus", "Записать"], objects: ["site", "Объекты"], report: ["report", "Отчёты"] };
function drawTabs() {
  tabs.hidden = stack.length > 0;
  tabs.replaceChildren(...Object.entries(LABEL).filter(([k]) => k !== "add" || start.me.write).map(([k, [i, l]]) =>
    h("button", { class: k === "add" ? "add" : "", "aria-current": k === tab ? "page" : null, onclick: () => k === "add" ? (haptic.tap(), ctx.compose()) : (haptic.tap(), setTab(k)) },
      k === "add" ? h("span", null, icon(i)) : icon(i), l)));
}
function setTab(name) { if (!stack.length) state.scroll[tab] = 0; stack = []; tab = name; show(); scrollTo(0, 0); }
function push(v) { (stack.at(-1) || { set y(y) { state.scroll[tab] = y; } }).y = scrollY; stack.push(v); show(); scrollTo(0, 0); }
function pop() {
  const v = stack.pop();
  if (v?.name === "form") { guardClose(false); if (v.form.id == null) draft = isDirty(v.form) ? v.form : null; }
  show(); const y = stack.length ? stack.at(-1).y : state.scroll[tab]; requestAnimationFrame(() => scrollTo(0, y || 0));
}

const period = p => { const k = p === "r" ? "r" : ""; const code = state[k + "period"]; return `period=${code}` + (code === "custom" ? `&from=${state[k + "from"]}&to=${state[k + "to"]}` : ""); };
function periodPicker(p, onchange) {
  const P = p === "r" ? "r" : "", from = P + "from", to = P + "to";
  const sel = h("select.input", { "aria-label": "Период", onchange: () => {
    state[P + "period"] = sel.value;
    if (sel.value === "custom" && !state[from]) { state[from] = start.today.slice(0, 8) + "01"; state[to] = start.today; }
    onchange(true);
  } }, start.periods.map(x => h("option", { value: x.code, selected: x.code === state[P + "period"] }, x.name)));
  const d = (key, label) => h("input.input", { type: "date", "aria-label": label, max: start.today, value: state[key], onchange: e => { if (e.target.value) { state[key] = e.target.value; onchange(false); } } });
  return h("div", null, sel, state[P + "period"] === "custom" && h("div.row2", { style: "margin-top:8px" }, d(from, "С какого числа"), d(to, "По какое число")));
}

const SCREENS = {
  home(only) { load("home", into(S.home), root, only); },

  list() {
    const box = h("div", { style: "margin-top:12px" });
    let timer;
    const search = h("input.input", { type: "search", placeholder: "Имя, объект, сумма или номер", "aria-label": "Поиск операций", value: state.q, enterkeyhint: "search",
      oninput: () => { state.q = search.value; filters.hidden = !!state.q.trim(); clearTimeout(timer); timer = setTimeout(run, 300); } });
    const filters = h("div", { style: "display:grid;gap:8px;margin-top:8px", hidden: !!state.q.trim() },
      seg([["", "Все"], ["expense", "Расходы"], ["income", "Приходы"]], state.type, v => { state.type = v; show(); }), periodPicker("", () => show()));
    const run = () => {
      const q = state.q.trim(), path = q ? "tx?q=" + encodeURIComponent(q) : `tx?type=${state.type}&${period("")}`;
      const draw = d => {
        const more = d.more && h("button.btn", { style: "width:100%;margin-top:12px", onclick: async () => {
          more.disabled = true;
          try { const n = await api(`${path}&offset=${d.items.length}`); const all = { items: [...d.items, ...n.items], more: n.more }; cache.set(path, all); draw(all); } catch (e) { fail(e); more.disabled = false; }
        } }, "Показать ещё");
        box.replaceChildren(...(d.items.length ? S.opsByDay(d.items, ctx) : [h("div.sheet", null, S.empty(q ? "Ничего не нашлось. Попробуйте часть имени или точную сумму." : "За этот период операций нет."))]), more || "");
      };
      load(path, draw, box);
    };
    root.replaceChildren(h("div.head", { style: "margin-bottom:12px" }, h("h1", null, "Операции")), search, filters, box);
    run();
  },

  objects() {
    const box = h("div", { style: "margin-top:12px" });
    root.replaceChildren(h("div.head", { style: "margin-bottom:12px" }, h("h1", null, "Объекты")),
      seg([["active", "В работе"], ["closed", "Закрытые"]], state.objects, v => { state.objects = v; show(); }), box);
    load("objects?status=" + state.objects, into(S.objects, box), box);
  },

  report(only) {
    const box = h("div");
    const kinds = [["summary", "Сводка"], ["payroll", "Зарплата"], ["debts", "Долги"], ["forecast", "Прогноз"]];
    root.replaceChildren(h("div.head", { style: "margin-bottom:12px" }, h("h1", null, "Отчёты")),
      seg(kinds, state.report, v => { state.report = v; show(); }),
      state.report === "summary" ? h("div", { style: "margin-top:8px" }, periodPicker("r", () => show())) : "", box);
    const [path, fn] = { summary: ["report?" + period("r"), S.summary], payroll: ["payroll?month=" + state.month, S.payrollView], debts: ["debts", S.debtsView], forecast: ["forecast", S.forecastView] }[state.report];
    load(path, into(fn, box), box, only);
  },
};

const DETAIL = {
  tx: v => load("tx/" + v.id, into(S.txView, root, v.back)),
  object: v => load("objects/" + v.id, into(S.objectView, root, v.back)),
  close: v => load("home", into(S.closeDay, root, v.back)),
  photo(v) {
    seq++;
    const box = h("div.photo", { role: "status" }, h("p.muted", null, "Загружаю фото…"));
    root.replaceChildren(box); v.back?.();
    photoUrl(v.id).then(src => box.replaceChildren(h("img", { src, alt: "Фото к операции" }))).catch(e => failure(e, () => show()));
  },
  form(v) {
    seq++;
    const box = h("div.enter");
    root.replaceChildren(h("div.head", null, h("h1", null, v.form.id ? `Операция #${v.form.id}` : "Новая операция"),
      v.form.id == null && isDirty(v.form) && h("button.link", { onclick: () => { v.form = draft = blank(start); guardClose(false); show(); } }, "Очистить")), box);
    v.back?.();
    renderForm(box, v.form, { start, fail, hush: () => toastBox.replaceChildren(), done(r, text, lost) {
      if (draft === v.form) draft = null;
      cache.clear(); refreshStart();
      if (stack.at(-1) !== v) return toast((lost ? "Записано без фото: " : "Записано: ") + text);  // пока записывали, открыли другой экран
      stack.pop();
      if (lost) { push({ name: "tx", id: r.id }); return toast("Операция записана, но фото не загрузилось. Добавьте его ещё раз."); }
      if (v.form.id != null) { show(); return toast("Сохранено: " + text); }
      if (!r.created) { push({ name: "tx", id: r.id }); return toast("Эта операция уже была записана"); }
      const [next, ...queue] = v.form.queue;
      if (next) ctx.compose({ ...parsed(next), type: next.type || "expense", part: [v.form.part[0] + 1, v.form.part[1]], queue });
      else { show(); scrollTo(0, 0); }
      toast("Записано: " + text, "Отменить", () => ctx.act(`tx/${r.id}/cancel`, {}, `Операция #${r.id} отменена`));
    } });
  },
};

function show(cachedOnly = false) {
  setAction(null);
  const v = stack.at(-1), own = backButton(v ? pop : null);
  drawTabs();
  if (!v) return SCREENS[tab](cachedOnly);
  v.back = own ? () => root.prepend(h("button.link", { onclick: pop }, icon("back"), "Назад")) : null;
  DETAIL[v.name](v);
}

// ---------------------------------------------------------------- запуск

async function boot() {
  root.replaceChildren(...[1, 2, 3].map(() => h("div.skel")));
  try { start = await api("start"); } catch (e) { return failure(e, boot); }
  show();
  const to = new URLSearchParams(location.search).get("to");
  if (to) ctx.go(to);
}
document.addEventListener("visibilitychange", () => { // вернулись в приложение — показываем свежие данные
  if (document.visibilityState === "visible" && start && !["form", "close"].includes(stack.at(-1)?.name)) show();
});
boot();
