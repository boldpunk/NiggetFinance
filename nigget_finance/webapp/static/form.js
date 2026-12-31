// Форма операции: сумма → валюта → кому → объект. Кнопка внизу всегда говорит, чего не хватает.
import { api, h, icon, seg, haptic, setAction, guardClose, num, money, minus, plus, shift, shortDate, dayMonth, SIGN } from "./core.js";

const KIND = { employee: "сотрудник", assembler: "сборщик", partner: "партнёр" };
const newKey = () => Date.now() * 1000 + Math.floor(Math.random() * 1000);

export const blank = (start, patch = {}) => ({
  id: null, version: null, key: newKey(), type: "expense", items: [{ amount: "", currency: null, account_id: null }],
  person: null, category_id: null, object: "", note: "", date: start.today, accrual_id: null, raw: "", unknown: "", ...patch,
});
export const isDirty = f => !!(f && (f.items.some(i => i.amount) || f.person || f.category_id || f.note));

const clean = s => s.replace(/[^\d.,]/g, "").replace(/,/g, ".").replace(/(\..*)\./g, "$1");
const valid = s => /^\d{1,15}(\.\d{1,2})?$/.test(s) && /[1-9]/.test(s);
const show = s => { const [a, b] = s.split("."); return (a ? num(a) : "") + (b === undefined ? "" : "." + b); };

export function renderForm(root, f, ctx) {
  const { start, done, fail, hush } = ctx;
  let warnings = null, busy = false, partnerDebts = [], whoQuery = "", oneLine = null;
  const accounts = c => {
    const list = start.accounts.filter(a => a.currency === c);
    // операция могла пройти с подотчётного счёта: он не в общем списке, но должен остаться выбранным
    for (const i of f.items) if (i.account_id && i.account && i.currency === c && !list.some(a => a.id === i.account_id)) list.push({ id: i.account_id, name: i.account, currency: c });
    return list;
  };
  const setCurrency = (it, c) => {
    it.currency = c;
    const list = accounts(c), def = list.filter(a => a.default);
    it.account_id = def.length === 1 ? def[0].id : list.length === 1 ? list[0].id : null;
  };
  for (const it of f.items) if (it.currency && !it.account_id) setCurrency(it, it.currency);

  const changed = () => {
    warnings = null;
    const debt = partnerDebts.find(d => d.id === f.accrual_id);
    if (debt && !inCurrency(debt)) f.accrual_id = null;
    if (!f.id) guardClose(isDirty(f)); draw(); };

  function missing() {
    for (const it of f.items) {
      if (!valid(it.amount)) return "Укажите сумму";
      if (!it.currency) return "Выберите валюту";
      if (!it.account_id) return "Выберите счёт";
    }
    if (f.type === "income" ? !f.category_id : !(f.person || f.category_id)) return f.type === "income" ? "Выберите, откуда деньги" : "Выберите, кому или на что";
    return "";
  }

  async function submit() {
    if (busy) return;
    busy = true; action();
    try {
      const r = await api("tx", {
        id: f.id ?? undefined, version: f.version ?? undefined, key: f.key, type: f.type, date: f.date, object: f.object, note: f.note, raw: f.raw,
        items: f.items.map(({ amount, currency, account_id }) => ({ amount, currency, account_id })),
        person: f.person ? { kind: f.person.kind, id: f.person.id ?? undefined, name: f.person.name } : null,
        category_id: f.category_id, accrual_id: f.accrual_id, confirm: !!warnings,
      });
      busy = false;
      if (r.warnings) { warnings = r.warnings; hush(); haptic.fail(); draw(); root.querySelector(".note")?.scrollIntoView({ block: "center", behavior: "smooth" }); return; }
      haptic.ok(); guardClose(false);
      done(r, summary());
    } catch (e) { busy = false; haptic.fail(); fail(e); action(); }
  }
  const summary = () => f.items.map(i => (f.type === "income" ? plus : minus)(i.amount, i.currency)).join(", ");
  function action() {
    const m = missing();
    if (busy) return setAction("Записываю…", null);
    if (m) return setAction(m, null);
    setAction(warnings ? "Записать всё равно" : f.id ? "Сохранить " + summary() : "Записать " + summary(), submit);
  }

  // ------------------------------------------------------------ сумма
  function amountRow(it, i) {
    const input = h("input.input", { inputmode: "decimal", autocomplete: "off", placeholder: "0", "aria-label": "Сумма", value: show(it.amount) });
    const thousand = h("button.chip.mono", { onclick: () => { it.amount = it.amount.split(".")[0] + "000"; input.value = show(it.amount); touch(); } }, "000");
    const touch = () => { thousand.hidden = !/^[1-9]\d{0,8}$/.test(it.amount); warnings = null; if (!f.id) guardClose(isDirty(f)); action(); };
    input.addEventListener("input", () => {
      // разряды расставляются на ходу, курсор остаётся у той же цифры
      const right = clean(input.value.slice(input.selectionStart)).length;
      it.amount = clean(input.value).replace(/^0+(?=\d)/, "").replace(/(\.\d\d).+/, "$1").slice(0, 18);
      input.value = show(it.amount);
      let pos = input.value.length;
      for (let left = right; pos > 0 && left > 0; pos--) if (/[\d.]/.test(input.value[pos - 1])) left--;
      input.setSelectionRange(pos, pos); touch();
    });
    thousand.hidden = !/^[1-9]\d{0,8}$/.test(it.amount);
    const list = it.currency ? accounts(it.currency) : [];
    return h("div", null,
      h("div.amount", null, input, seg([["USD", "$"], ["UZS", "сум"]], it.currency, c => { setCurrency(it, c); changed(); })),
      h("div.under", null, thousand,
        list.length > 1 && h("select.input", { "aria-label": "Счёт", onchange: e => { it.account_id = +e.target.value || null; changed(); } },
          !it.account_id && h("option", { value: "" }, "Выберите счёт"),
          list.map(a => h("option", { value: a.id, selected: a.id === it.account_id }, a.name))),
        f.items.length > 1 && h("button.x", { "aria-label": "Убрать сумму", onclick: () => { f.items.splice(i, 1); changed(); } }, icon("close"))));
  }

  // ------------------------------------------------------------ кому / на что
  const cats = () => start.categories.filter(c => c.group === (f.type === "income" ? "income" : "other"));
  function pickPerson(p) { haptic.tap(); f.person = p; f.category_id = null; f.accrual_id = null; f.unknown = ""; whoQuery = ""; loadDebts(); changed(); }
  function pickCategory(id) { haptic.tap(); f.category_id = id; if (f.type === "expense") f.person = null; f.accrual_id = null; f.unknown = ""; whoQuery = ""; partnerDebts = []; changed(); }

  function who() {
    if (f.type === "income") {
      return h("div.field", null, h("div.label", null, "Откуда деньги"),
        h("div.chips", null, cats().map(c => h("button.chip", { "aria-pressed": String(c.id === f.category_id), onclick: () => pickCategory(c.id) }, c.name))),
        f.person && h("p.muted.small", null, "Человек: " + f.person.name));
    }
    const cat = start.categories.find(c => c.id === f.category_id);
    if (f.person || f.category_id) {
      const name = f.person ? f.person.name : cat ? cat.name : f.category_name || "Категория";
      const kind = f.person ? KIND[f.person.kind] + (f.person.id ? "" : ", новый: добавится в справочник") : "расход";
      return h("div.field", null, h("div.label", null, "Кому или на что"),
        h("div.picked", null, h("span", null, h("b", null, name), h("span.muted", null, " · " + kind)),
          h("button", { "aria-label": "Выбрать другого", onclick: () => { f.person = null; f.category_id = null; f.accrual_id = null; partnerDebts = []; changed(); } }, icon("close"))),
        debts());
    }
    const found = h("div.found");
    const input = h("input.input", { placeholder: "Имя или статья расхода", autocomplete: "off", value: whoQuery || f.unknown, "aria-label": "Кому или на что",
      oninput: () => { whoQuery = input.value; f.unknown = ""; fill(); } });
    const fill = () => {
      const q = (whoQuery || f.unknown).trim(), low = q.toLowerCase();
      const all = [...start.people.map(p => ({ name: p.name, tag: KIND[p.kind], pick: () => pickPerson(p) })),
        ...cats().map(c => ({ name: c.name, tag: "расход", pick: () => pickCategory(c.id) }))];
      const hit = low ? all.filter(x => x.name.toLowerCase().includes(low)) : [];
      hit.sort((a, b) => (b.name.toLowerCase().startsWith(low) - a.name.toLowerCase().startsWith(low)) || a.name.localeCompare(b.name, "ru"));
      const exact = hit.some(x => x.name.toLowerCase() === low);
      found.replaceChildren(...hit.slice(0, 20).map(x => h("button", { onclick: x.pick }, x.name, h("small", null, x.tag))),
        ...(q.length > 1 && !exact ? Object.entries(KIND).map(([kind, label]) =>
          h("button", { onclick: () => pickPerson({ kind, id: null, name: q[0].toUpperCase() + q.slice(1) }) }, `Добавить «${q}»`, h("small", null, "новый " + label))) : []));
      found.hidden = !found.childElementCount; chips.hidden = !!q;
    };
    const chips = h("div.chips", { style: "margin-top:8px" }, start.frequent.length
      ? start.frequent.map(x => h("button.chip", { onclick: () => x.kind === "category" ? pickCategory(x.id) : pickPerson(x) }, x.name))
      : cats().map(c => h("button.chip", { onclick: () => pickCategory(c.id) }, c.name)));
    fill();
    return h("div.field", null, h("div.label", null, "Кому или на что"), input, found, chips);
  }

  async function loadDebts() {
    partnerDebts = [];
    if (f.type !== "expense" || f.person?.kind !== "partner" || !f.person.id) return;
    const id = f.person.id;
    try { const r = await api(`partner/${id}/debts`); if (f.person?.id === id && root.isConnected) { partnerDebts = r.items; draw(); } } catch { /* зачёт необязателен */ }
  }
  const inCurrency = d => f.items.some(i => !i.currency || i.currency === d.currency);
  const debts = () => partnerDebts.some(inCurrency) ? h("div", { style: "margin-top:12px" }, h("p.muted.small", { style: "margin-bottom:6px" }, "Есть долг этому партнёру. Зачесть оплату?"),
    h("div.chips", null, partnerDebts.filter(inCurrency).map(d => h("button.chip", { "aria-pressed": String(f.accrual_id === d.id),
      onclick: () => { f.accrual_id = f.accrual_id === d.id ? null : d.id; changed(); } },
      `${money(d.left, d.currency)} от ${shortDate(d.date)}${d.object ? ", " + d.object : ""}`)))) : null;

  // ------------------------------------------------------------ объект, дата, примечание
  function objectField() {
    if (f.object) return h("div.field", null, h("div.label", null, "Объект"),
      h("div.picked", null, h("b", null, f.object), h("button", { "aria-label": "Убрать объект", onclick: () => { f.object = ""; changed(); } }, icon("close"))));
    const pick = name => { haptic.tap(); f.object = name; changed(); };
    const found = h("div.found", { hidden: true });
    const chips = h("div.chips", { style: "margin-top:8px" }, start.recent_objects.map(n => h("button.chip", { onclick: () => pick(n) }, n)));
    const input = h("input.input", { placeholder: "Необязательно", autocomplete: "off", "aria-label": "Объект", oninput: () => {
      const q = input.value.trim(), low = q.toLowerCase(), hit = low ? start.objects.filter(o => o.toLowerCase().includes(low)) : [];
      found.replaceChildren(...hit.slice(0, 20).map(o => h("button", { onclick: () => pick(o) }, o)),
        ...(q && !hit.some(o => o.toLowerCase() === low) ? [h("button", { onclick: () => pick(q) }, `Добавить «${q}»`, h("small", null, "новый объект"))] : []));
      found.hidden = !q; chips.hidden = !!q;
    } });
    return h("div.field", null, h("div.label", null, "Объект"), input, found, chips);
  }
  function dateField() {
    const y = shift(start.today, -1), other = f.date !== start.today && f.date !== y;
    const picker = h("input.input", { type: "date", max: start.today, value: f.date, "aria-label": "Другая дата", hidden: !other,
      onchange: e => { if (e.target.value) { f.date = e.target.value; changed(); } } });
    return h("div.field", null, h("div.label", null, "Дата"), h("div.chips", null,
      [[start.today, "Сегодня"], [y, "Вчера"]].map(([d, l]) => h("button.chip", { "aria-pressed": String(f.date === d), onclick: () => { haptic.tap(); f.date = d; changed(); } }, l)),
      h("button.chip", { "aria-pressed": String(other), onclick: () => { picker.hidden = false; try { picker.showPicker(); } catch { picker.focus(); } } }, other ? dayMonth(f.date) : "Другая")),
      h("div", { style: "margin-top:8px" }, picker));
  }
  const noteField = () => h("div.field", null, h("div.label", null, "Примечание"),
    h("input.input", { placeholder: "Необязательно", "aria-label": "Примечание", maxlength: 500, value: f.note, oninput: e => { f.note = e.target.value; warnings = null; action(); } }));

  // ------------------------------------------------------------ одной строкой
  function lineField() {
    if (f.id) return null;
    if (oneLine === null) return h("button.link", { onclick: () => { oneLine = ""; draw(); root.querySelector("#line")?.focus(); } }, "Написать одной строкой");
    const parse = async () => {
      try {
        const r = await api("parse", { text: oneLine });
        Object.assign(f, { type: r.type || f.type, person: r.person, category_id: r.category_id, unknown: r.unknown, object: r.object, note: r.note, raw: r.raw,
          items: r.items.map(i => ({ ...i, amount: i.amount.replace(/\.0+$/, "") })), accrual_id: null });
        oneLine = null; haptic.ok(); loadDebts(); changed();
      } catch (e) { haptic.fail(); fail(e); }
    };
    return h("form.field", { onsubmit: e => { e.preventDefault(); parse(); } }, h("label", { for: "line" }, "Операция одной строкой"),
      h("div", { style: "display:flex;gap:8px" }, h("input.input", { id: "line", placeholder: "500$ Охун — BYD", autocomplete: "off", enterkeyhint: "go", oninput: e => { oneLine = e.target.value; } }),
        h("button.btn", { onclick: parse }, "Заполнить")));
  }

  function draw() {
    root.replaceChildren(
      seg([["expense", "Расход"], ["income", "Приход"]], f.type, v => { if (v !== f.type) { f.type = v; f.category_id = null; f.accrual_id = null; partnerDebts = []; if (v === "expense") loadDebts(); changed(); } }),
      lineField() || "",
      h("div.field", null, h("div.label", null, "Сумма"), f.items.map(amountRow),
        f.items.length < 4 && h("button.link", { onclick: () => { f.items.push({ amount: "", currency: null, account_id: null }); changed(); } }, "Добавить ещё сумму")),
      who(), objectField(), dateField(), noteField(),
      warnings ? h("div.note.block", { role: "alert", style: "margin-top:20px" }, h("b", null, "Проверьте перед записью"), h("ul", null, warnings.map(w => h("li", null, w)))) : "");
    action();
  }
  draw(); loadDebts();
}
