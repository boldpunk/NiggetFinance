// Форма операции: сумма → валюта → кому → объект, либо перевод между счетами. Кнопка внизу всегда говорит, чего не хватает.
import { api, h, icon, seg, haptic, setAction, guardClose, pickPhoto, shrink, record, num, money, minus, plus, shift, shortDate, dayMonth, SIGN } from "./core.js";

const KIND = { employee: "сотрудник", assembler: "сборщик", partner: "партнёр" };
const newKey = () => Date.now() * 1000 + Math.floor(Math.random() * 1000);

export const blank = (start, patch = {}) => ({
  id: null, version: null, key: newKey(), type: "expense", items: [{ amount: "", currency: null, account_id: null }],
  person: null, category_id: null, object: "", note: "", date: start.today, accrual_id: null, raw: "", unknown: "",
  from_id: null, to_id: null, rate: "", to_amount: "", heard: "", part: null, queue: [], photos: [], ...patch,
});
export const isDirty = f => !!(f && (f.items.some(i => i.amount) || f.person || f.category_id || f.note || f.photos.length));

/** Ответ сервера «что понял из строки, голоса или чека» → поля формы. */
export const parsed = r => ({
  type: r.type, person: r.person, category_id: r.category_id, unknown: r.unknown, object: r.object, note: r.note, raw: r.raw, accrual_id: null,
  items: r.items.length ? r.items.map(i => ({ ...i, amount: trim(i.amount) })) : [{ amount: "", currency: null, account_id: null }],
});

export const trim = s => String(s).replace(/(\.\d\d)\d+$/, "$1").replace(/\.0*$/, "");
const MAX_SECONDS = 120, MAX_PHOTOS = 5;

// обмен считается в целых тийинах и центах, как на сервере: без дробных чисел и с тем же округлением
const cents = s => { const [a, b = ""] = s.split("."); return BigInt(a || "0") * 100n + BigInt((b + "00").slice(0, 2)); };
const uncents = n => trim(`${n / 100n}.${String(n % 100n).padStart(2, "0")}`);
const div = (a, b) => (a * 2n + b) / (b * 2n);
export const convert = (amount, rate, from) => uncents(from === "USD" ? div(cents(amount) * cents(rate), 100n) : div(cents(amount) * 100n, cents(rate)));
export const rateOf = (amount, got, from) => uncents(from === "USD" ? div(cents(got) * 100n, cents(amount)) : div(cents(amount) * 100n, cents(got)));

const clean = s => s.replace(/[^\d.,]/g, "").replace(/,/g, ".").replace(/(\..*)\./g, "$1");
const valid = s => /^\d{1,15}(\.\d{1,2})?$/.test(s) && /[1-9]/.test(s);
const show = s => { const [a, b] = s.split("."); return (a ? num(a) : "") + (b === undefined ? "" : "." + b); };

export function renderForm(root, f, ctx) {
  const { start, done, fail, hush } = ctx;
  let warnings = null, busy = false, partnerDebts = [], whoQuery = "", oneLine = null, rec = null, wait = "", manualGot = false;  // manualGot — человек ввёл полученную сумму сам, считаем курс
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

  // ------------------------------------------------------------ перевод
  const bank = [...start.accounts, ...(f.extra || []).filter(x => !start.accounts.some(a => a.id === x.id))];
  const acc = id => bank.find(a => a.id === id);
  const cross = () => { const a = acc(f.from_id), b = acc(f.to_id); return !!(a && b && a.currency !== b.currency); };
  function toTransfer() {
    const def = c => { const l = start.accounts.filter(a => a.currency === c); return (l.find(a => a.default) || (l.length === 1 ? l[0] : null))?.id ?? null; };
    f.items = f.items.slice(0, 1);
    const cur = f.items[0].currency || "USD";
    f.from_id ??= f.items[0].account_id || def(cur); f.to_id ??= def(cur === "USD" ? "UZS" : "USD");
  }
  if (f.type === "transfer" && !f.id) toTransfer();

  function missing() {
    if (f.type === "transfer") {
      if (!f.from_id || !f.to_id) return "Выберите счёт";
      if (f.from_id === f.to_id) return "Выберите два разных счёта";
      if (!valid(f.items[0].amount)) return "Укажите сумму";
      return cross() && !(valid(f.rate) && valid(f.to_amount)) ? "Укажите курс или сколько получили" : "";
    }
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
        ...(f.type === "transfer" ? { from_id: f.from_id, to_id: f.to_id, amount: f.items[0].amount, ...(cross() ? { to_amount: f.to_amount, rate: f.rate } : {}) } : {}),
        items: f.items.map(({ amount, currency, account_id }) => ({ amount, currency, account_id })),
        person: f.person ? { kind: f.person.kind, id: f.person.id ?? undefined, name: f.person.name } : null,
        category_id: f.category_id, accrual_id: f.accrual_id, confirm: !!warnings,
      });
      if (r.warnings) { busy = false; warnings = r.warnings; hush(); haptic.fail(); draw(); root.querySelector(".note")?.scrollIntoView({ block: "center", behavior: "smooth" }); return; }
      // операция уже записана: фото прикладываются следом, по одному
      while (f.photos.length) {
        if (root.isConnected) setAction("Сохраняю фото…", null);
        try { await api(`tx/${r.id}/photo`, f.photos[0].blob); URL.revokeObjectURL(f.photos.shift().url); } catch { break; }
      }
      busy = false; haptic.ok(); guardClose(false);
      done(r, summary(), f.photos.length);
    } catch (e) { busy = false; haptic.fail(); fail(e); action(); }
  }
  const summary = () => f.type === "transfer"
    ? money(f.items[0].amount, acc(f.from_id).currency) + (cross() ? " → " + money(f.to_amount, acc(f.to_id).currency) : "")
    : f.items.map(i => (f.type === "income" ? plus : minus)(i.amount, i.currency)).join(", ");
  function action() {
    if (!root.isConnected) return;
    if (rec) return setAction("Готово, заполнить", listen);
    if (wait) return setAction(wait, null);
    const m = missing();
    if (busy) return setAction("Записываю…", null);
    if (m) return setAction(m, null);
    setAction(warnings ? "Записать всё равно" : (f.id ? "Сохранить " : f.type !== "transfer" ? "Записать " : cross() ? "Обменять " : "Перевести ") + summary(), submit);
  }

  // ------------------------------------------------------------ сумма
  function sumInput(label, value, onsum) {
    const input = h("input.input", { inputmode: "decimal", autocomplete: "off", placeholder: "0", "aria-label": label, value: show(value) });
    input.addEventListener("input", () => {
      // разряды расставляются на ходу, курсор остаётся у той же цифры
      const right = clean(input.value.slice(input.selectionStart)).length;
      const sum = clean(input.value).replace(/^0+(?=\d)/, "").replace(/(\.\d\d).+/, "$1").slice(0, 18);
      input.value = show(sum);
      let pos = input.value.length;
      for (let left = right; pos > 0 && left > 0; pos--) if (/[\d.]/.test(input.value[pos - 1])) left--;
      input.setSelectionRange(pos, pos); onsum(sum);
    });
    return input;
  }
  const typed = () => { warnings = null; if (!f.id) guardClose(isDirty(f)); action(); };
  const SHORT = /^[1-9]\d{0,8}$/;  // к такой сумме можно дописать три нуля
  const thousands = (get, set) => h("button.chip.mono", { hidden: !SHORT.test(get()), onclick: () => set(get() + "000") }, "000");

  function amountRow(it, i) {
    const input = sumInput("Сумма", it.amount, s => { it.amount = s; touch(); });
    const thousand = thousands(() => it.amount, s => { it.amount = s; input.value = show(s); touch(); });
    const touch = () => { thousand.hidden = !SHORT.test(it.amount); typed(); };
    const list = it.currency ? accounts(it.currency) : [];
    return h("div", null,
      h("div.amount", null, input, seg([["USD", "$"], ["UZS", "сум"]], it.currency, c => { setCurrency(it, c); changed(); })),
      h("div.under", null, thousand,
        list.length > 1 && h("select.input", { "aria-label": "Счёт", onchange: e => { it.account_id = +e.target.value || null; changed(); } },
          !it.account_id && h("option", { value: "" }, "Выберите счёт"),
          list.map(a => h("option", { value: a.id, selected: a.id === it.account_id }, a.name))),
        f.items.length > 1 && h("button.x", { "aria-label": "Убрать сумму", onclick: () => { f.items.splice(i, 1); changed(); } }, icon("close"))));
  }

  // ------------------------------------------------------------ перевод: откуда, куда, курс
  function transferFields() {
    const it = f.items[0], a = acc(f.from_id), b = acc(f.to_id), x = cross();
    const pick = (label, key) => h("select.input", { "aria-label": label, onchange: e => {
        const was = acc(f[key])?.currency; f[key] = +e.target.value || null;
        if (acc(f[key])?.currency !== was) { f.to_amount = ""; manualGot = false; }  // сумма была в другой валюте
        recount(); changed(); } },
      !f[key] && h("option", { value: "" }, "Выберите счёт"),
      bank.map(v => h("option", { value: v.id, selected: v.id === f[key] }, v.name + (v.balance == null ? "" : ` (${money(v.balance, v.currency)})`))));
    // считаем недостающее: по курсу — сколько получили, по полученной сумме — курс
    const recount = () => {
      if (!cross() || !valid(it.amount)) return;
      const from = acc(f.from_id).currency;
      if (manualGot && valid(f.to_amount)) f.rate = rateOf(it.amount, f.to_amount, from);
      else if (valid(f.rate)) f.to_amount = convert(it.amount, f.rate, from);
    };
    const sync = () => { recount(); rate.value = show(f.rate); got.value = show(f.to_amount); more.hidden = !SHORT.test(it.amount); typed(); };
    const input = sumInput("Сколько отдали", it.amount, s => { it.amount = s; sync(); });
    const more = thousands(() => it.amount, s => { it.amount = s; input.value = show(s); sync(); });
    const rate = sumInput("Курс, сум за 1 $", f.rate, s => { f.rate = s; manualGot = false; recount(); got.value = show(f.to_amount); typed(); });
    const got = sumInput("Сколько получили", f.to_amount, s => { f.to_amount = s; manualGot = true; recount(); rate.value = show(f.rate); typed(); });
    const now = start.rate && trim(start.rate);
    return [
      h("div.field", null, h("div.label", null, "Со счёта"), pick("Со счёта", "from_id")),
      h("div.field", null, h("div.label.split", null, "На счёт", h("button.link", { onclick: () => { haptic.tap(); [f.from_id, f.to_id] = [f.to_id, f.from_id];
        if (x && f.to_amount) [it.amount, f.to_amount] = [f.to_amount, it.amount]; else recount();
        changed(); } }, icon("swap"), "Поменять местами")), pick("На счёт", "to_id")),
      h("div.field", null, h("div.label", null, x ? "Отдали" : "Сумма"), h("div.amount", null, input, h("span.unit", null, a ? SIGN[a.currency] : "")), h("div.under", null, more)),
      x && h("div.field", null, h("div.label", null, "Курс, сум за 1 $"), rate,
        now && h("div.under", null, h("button.chip", { onclick: () => { haptic.tap(); f.rate = now; manualGot = false; recount(); rate.value = show(f.rate); got.value = show(f.to_amount); typed(); } }, "Текущий: " + num(now)))),
      x && h("div.field", null, h("div.label", null, "Получили"), h("div.amount", null, got, h("span.unit", null, SIGN[b.currency])),
        h("p.muted.small", { style: "margin-top:6px" }, "Достаточно курса или полученной суммы: второе посчитается само.")),
    ];
  }

  // ------------------------------------------------------------ голос и фото
  async function listen() {
    if (rec) {
      const r = rec; rec = null; clearInterval(r.timer); wait = "Распознаю…"; draw();
      try {
        const a = await api("voice", await r.stop());
        wait = ""; if (!root.isConnected) return;
        const [first, ...rest] = a.forms, keep = f.object;
        Object.assign(f, parsed(first), { type: first.type || (f.type === "transfer" ? "expense" : f.type), object: first.object || keep, heard: a.text, queue: rest, part: rest.length ? [1, a.forms.length] : null });
        if (f.type === "transfer") toTransfer();
        for (const it of f.items) if (it.currency && !it.account_id) setCurrency(it, it.currency);
        haptic.ok(); loadDebts(); changed();
      } catch (e) { wait = ""; haptic.fail(); fail(e); draw(); }
      return;
    }
    try {
      const r = await record();
      if (!root.isConnected) return r.cancel();
      haptic.tap(); const from = Date.now();
      r.timer = setInterval(() => {
        if (!root.isConnected) { clearInterval(r.timer); rec = null; return r.cancel(); }
        const s = Math.floor((Date.now() - from) / 1000), t = root.querySelector(".rec .mono");
        if (t) t.textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
        if (s >= MAX_SECONDS && rec) listen();
      }, 250);
      rec = r; draw();
    } catch (e) { haptic.fail(); fail(e); }
  }
  async function addPhoto(read) {
    if (f.photos.length >= MAX_PHOTOS) return fail({ message: `Не больше ${MAX_PHOTOS} фото за раз.` });
    const file = await pickPhoto();
    let blob; try { blob = await shrink(file); } catch (e) { return fail(e); }
    f.photos.push({ blob, url: URL.createObjectURL(blob) });
    if (!root.isConnected) return;
    if (!read || f.items.some(i => i.amount)) return changed();
    wait = "Читаю чек…"; draw();
    try {
      const r = await api("receipt", blob);
      wait = ""; if (!root.isConnected) return;
      if (!r.form) { fail({ message: "Сумму на фото не нашёл, введите её сами. Фото приложу к операции." }); return changed(); }
      if (f.items.some(i => i.amount)) return changed();  // пока читали, сумму уже ввели
      const p = parsed(r.form), chosen = f.person || f.category_id;
      Object.assign(f, { items: p.items, raw: p.raw, heard: r.text, seen: r.date, object: f.object || p.object, note: f.note || p.note },
        chosen || f.type === "income" ? {} : { person: p.person, category_id: p.category_id, unknown: p.unknown });
      for (const it of f.items) if (it.currency && !it.account_id) setCurrency(it, it.currency);
      haptic.ok(); loadDebts(); changed();
    } catch (e) { wait = ""; haptic.fail(); fail(e); draw(); }
  }
  function quick() {
    if (f.id || f.type === "transfer") return null;
    if (rec) return h("div.rec", null, h("span.dot"), h("span.mono", { role: "timer" }, "0:00"), h("span.muted.small", null, "Скажите сумму, кому и объект"),
      h("button.link", { onclick: () => { clearInterval(rec.timer); rec.cancel(); rec = null; draw(); } }, "Отмена"));
    if (wait) return h("div.rec", { role: "status" }, h("span.muted", null, wait));
    return [f.part && h("p.small", { style: "margin-top:16px" }, h("b", null, `Операция ${f.part[0]} из ${f.part[1]}`), h("span.muted", null, f.queue.length ? ". Следующая откроется после записи." : ", последняя.")),
      f.heard ? h("p.muted.small", { style: `margin-top:${f.part ? 4 : 16}px` }, `Распознано: «${f.heard}»`) : "",
      !f.part && h("div.quick", null, h("button.btn", { onclick: listen }, icon("mic"), "Голосом"), h("button.btn", { onclick: () => addPhoto(true) }, icon("camera"), "Фото чека")),
      !f.part && lineField()];
  }
  const photosField = () => (f.photos.length || (f.type === "transfer" && !f.id)) && h("div.field", null, h("div.label", null, "Фото"), h("div.thumbs", null,
    f.photos.map((p, i) => h("div.thumb", null, h("img", { src: p.url, alt: `Фото ${i + 1}` }),
      h("button", { "aria-label": `Убрать фото ${i + 1}`, onclick: () => { URL.revokeObjectURL(p.url); f.photos.splice(i, 1); changed(); } }, icon("close")))),
    f.photos.length < MAX_PHOTOS && h("button.thumb.add", { onclick: () => addPhoto(false) }, icon("camera"), "Добавить")));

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
      h("button.chip", { "aria-pressed": String(other), onclick: () => { picker.hidden = false; try { picker.showPicker(); } catch { picker.focus(); } } }, other ? dayMonth(f.date) : "Другая"),
      f.seen && f.seen !== f.date && h("button.chip", { onclick: () => { haptic.tap(); f.date = f.seen; changed(); } }, "На чеке: " + dayMonth(f.seen))),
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
        Object.assign(f, parsed(r), { type: r.type || f.type, object: r.object || f.object });
        if (f.type === "transfer") toTransfer();
        oneLine = null; haptic.ok(); loadDebts(); changed();
      } catch (e) { haptic.fail(); fail(e); }
    };
    return h("form.field", { onsubmit: e => { e.preventDefault(); parse(); } }, h("label", { for: "line" }, "Операция одной строкой"),
      h("div", { style: "display:flex;gap:8px" }, h("input.input", { id: "line", placeholder: "500$ Охун — BYD", autocomplete: "off", enterkeyhint: "go", oninput: e => { oneLine = e.target.value; } }),
        h("button.btn", { onclick: parse }, "Заполнить")));
  }

  function draw() {
    if (!root.isConnected) return;
    const tr = f.type === "transfer";
    root.replaceChildren(
      f.id && tr ? "" : seg([["expense", "Расход"], ["income", "Приход"], ...(f.id ? [] : [["transfer", "Перевод"]])], f.type, v => { if (v !== f.type && !rec && !wait) { f.type = v; if (v === "transfer") toTransfer(); f.category_id = null; f.accrual_id = null; partnerDebts = []; if (v === "expense") loadDebts(); changed(); } }),
      ...[quick()].flat().filter(Boolean),
      ...(tr ? transferFields().filter(Boolean) : [h("div.field", null, h("div.label", null, "Сумма"), f.items.map(amountRow),
        f.items.length < 4 && h("button.link", { onclick: () => { f.items.push({ amount: "", currency: null, account_id: null }); changed(); } }, "Добавить ещё сумму")),
      who(), objectField()]), dateField(), noteField(), photosField() || "",
      warnings ? h("div.note.block", { role: "alert", style: "margin-top:20px" }, h("b", null, "Проверьте перед записью"), h("ul", null, warnings.map(w => h("li", null, w)))) : "");
    action();
  }
  draw(); loadDebts();
}
