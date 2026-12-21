"use strict";
const $ = s => document.querySelector(s), $$ = s => [...document.querySelectorAll(s)];
const form = $("#form"), results = $("#results"), F = form.elements;
let mode = "flights", state = null, airports = [], running = 0;

// --- helpers -------------------------------------------------------------------------------------------------------
function h(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k === "class") e.className = v;
    else if (v !== false && v != null) e.setAttribute(k, v === true ? "" : v);
  }
  e.append(...kids.flat().filter(k => k != null && k !== ""));
  return e;
}
const pad = n => String(n).padStart(2, "0");
const iso = d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const ahead = (n, from = new Date()) => { const d = new Date(from); d.setDate(d.getDate() + n); return iso(d); };
const local = s => new Date(s.length === 10 ? s + "T12:00" : s);
const dayText = (s, o = { weekday: "short", day: "numeric", month: "short" }) => local(s).toLocaleDateString("en-GB", o);
const span = (a, b) => b ? `${dayText(a)} – ${dayText(b)}` : dayText(a);
const duration = m => m == null ? "" : `${Math.floor(m / 60)}\u00a0h\u00a0${pad(m % 60)}\u00a0min`;
const stopsText = n => n == null ? "" : n === 0 ? "direct" : n === 1 ? "1 stop" : `${n} stops`;
function money(v, cur) {
  if (v == null) return "no price";
  try { return new Intl.NumberFormat("en-IE", { style: "currency", currency: cur, maximumFractionDigits: 0 }).format(v); }
  catch { return `${Math.round(v)} ${cur}`; }
}
function show(el, text) { el.textContent = text || ""; el.hidden = !text; }
async function api(path, body) {
  let r;
  try {
    r = await fetch(path, body && { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  } catch { throw new Error("Can't reach the hive. Are you on the home network?"); }
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || `The server answered ${r.status}`);
  return d;
}

// --- airport picker ------------------------------------------------------------------------------------------------
const fold = s => s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
function find(text) {
  const q = fold(text.trim());
  if (!q) return [];
  const hits = [];
  for (const a of airports) {
    let s = 0;
    if (a.code.toLowerCase() === q) s = 100;
    else if (a.fcity.startsWith(q)) s = 60;
    else if (a.fname.startsWith(q)) s = 50;
    else if (a.fcity.includes(" " + q) || a.fname.includes(" " + q)) s = 40;
    else if (q.length > 2 && a.fcountry.startsWith(q)) s = 30;
    else if (q.length > 2 && a.fmore.includes(q)) s = 25;
    if (s) hits.push([s + a.size * 8, a]);
  }
  return hits.sort((x, y) => y[0] - x[0] || x[1].code.localeCompare(y[1].code)).slice(0, 12).map(x => x[1]);
}
function direct(code, from) { return (state?.routes[code] || []).filter(o => from.includes(o)); }
function picker(host, label, from) {   // from: the airports to show direct flights for
  const id = host.id, input = h("input", {
    id: id + "-in", role: "combobox", "aria-expanded": "false", "aria-controls": id + "-list", "aria-autocomplete": "list",
    autocomplete: "off", spellcheck: "false", placeholder: "City or code",
  });
  const box = h("div", { class: "box" }, input), list = h("ul", { class: "options", id: id + "-list", role: "listbox", hidden: true });
  host.classList.add("picker");
  host.append(h("label", { class: "label", for: input.id }, label), box, list);
  let value = [], options = [], at = 0;
  const close = () => { list.hidden = true; input.setAttribute("aria-expanded", "false"); input.removeAttribute("aria-activedescendant"); };
  function chips() {
    box.querySelectorAll(".chip").forEach(c => c.remove());
    for (const code of value) {
      const a = airports.find(x => x.code === code), name = a ? `${a.city || a.name} ${code}` : code;
      input.before(h("button", { type: "button", class: "chip", "aria-label": `Remove ${name}`,
        onclick: () => { value = value.filter(x => x !== code); chips(); input.focus(); } }, name));
    }
    input.placeholder = value.length ? "add another" : "City or code";
  }
  function add(code) { if (!value.includes(code)) value.push(code); input.value = ""; close(); chips(); }
  function draw() {
    list.replaceChildren(...options.map((a, i) => h("li", {
      role: "option", id: `${id}-o${i}`, "aria-selected": String(i === at),
      onmousedown: e => { e.preventDefault(); add(a.code); },
    }, `${a.city || a.name} (${a.code})`, h("span", {}, `${a.name}, ${a.country}`),
      from && direct(a.code, from()).length ? h("span", { class: "direct" }, `direct from ${direct(a.code, from()).join(", ")}`) : "")));
    list.hidden = !options.length;
    input.setAttribute("aria-expanded", String(!list.hidden));
    if (options.length) { input.setAttribute("aria-activedescendant", `${id}-o${at}`); list.children[at].scrollIntoView({ block: "nearest" }); }
  }
  const suggest = () => {   // an empty box offers every place with a direct flight
    options = input.value.trim() ? find(input.value) : from ? airports.filter(a => direct(a.code, from()).length && !value.includes(a.code))
      .sort((a, b) => (a.city || a.name).localeCompare(b.city || b.name)) : [];
    if (from && input.value.trim()) options.sort((a, b) => !!direct(b.code, from()).length - !!direct(a.code, from()).length);
    at = 0; draw(); list.scrollTop = 0;
  };
  input.addEventListener("input", suggest);
  if (from) for (const type of ["focus", "click"]) input.addEventListener(type, () => { if (list.hidden) suggest(); });
  input.addEventListener("keydown", e => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (!options.length || list.hidden) return;
      e.preventDefault(); at = (at + (e.key === "ArrowDown" ? 1 : -1) + options.length) % options.length; draw();
    } else if ((e.key === "Enter" || e.key === ",") && input.value.trim()) { e.preventDefault(); commit(); }
    else if (e.key === "Escape" && !list.hidden) { e.preventDefault(); e.stopPropagation(); close(); }
    else if (e.key === "Backspace" && !input.value && value.length) { value.pop(); chips(); }
  });
  function commit() {   // take the highlighted match, or a typed code we have no name for
    const t = input.value.trim();
    if (!t) return;
    if (!list.hidden && options.length) add(options[at].code);
    else if (/^[a-z]{3}$/i.test(t)) add(t.toUpperCase());
  }
  input.addEventListener("blur", () => { commit(); close(); });
  return { get: () => { commit(); return [...value]; }, set: v => { value = [...(v || [])]; input.value = ""; close(); chips(); } };
}
const airport = code => airports.find(x => x.code === code);
const cityOf = code => { const a = airport(code); return a ? a.city || a.name : code; };
const origin = picker($("#origin"), "From"), destination = picker($("#destination"), "To", () => origin.get()), home = picker($("#home"), "Home airports");

// --- the form ------------------------------------------------------------------------------------------------------
for (let i = 0; i < 24; i++) F.leave_after.append(h("option", { value: i }, i ? `${pad(i)}:00` : "any time"));
for (let i = 24; i > 0; i--) F.leave_before.append(h("option", { value: i }, i < 24 ? `${pad(i)}:00` : "any time"));
const EXTRAS = { stops: "ANY", leave_after: "0", leave_before: "24", max_price: "", max_hours: "", airlines: "", exclude_airlines: "" };

function layout() {
  const round = !!F.round_trip.value;
  $$(".tabs button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.mode === mode)));
  $$("#form [data-for], #form [data-round]").forEach(e => {
    e.hidden = (e.dataset.for && !e.dataset.for.split(" ").includes(mode)) || ("round" in e.dataset && !round);
  });
  $(".route").classList.toggle("wide", mode === "explore");
  $("#destination").hidden = mode === "explore" && F.region.value !== "OWN";
  $("#flexhint").hidden = mode !== "explore" || F.flex.value === "0";
  const n = Object.entries(EXTRAS).filter(([k, v]) => F[k].value.trim() !== v && !F[k].closest("[hidden]")).length;
  $("#active").textContent = n ? `(${n} ${n === 1 ? "filter" : "filters"} on)` : "";
}
function fill(p) {
  mode = p.mode || "flights";
  origin.set(p.origin); destination.set(p.destination);
  const base = { region: "DIRECT", flex: 0, depart: ahead(30), return: ahead(37), from_date: ahead(14), to_date: ahead(44), nights: 7, ...EXTRAS,
    adults: state.settings.adults, children: state.settings.children, cabin: state.settings.cabin, currency: state.settings.currency };
  for (const k of Object.keys(base)) F[k].value = [].concat(p[k] ?? base[k]).join(", ");
  F.round_trip.value = p.round_trip === false ? "" : "1";
  F.more.checked = !!p.more;
  layout();
}
function read() {
  const p = { mode, origin: origin.get(), destination: destination.get(), round_trip: !!F.round_trip.value, more: F.more.checked };
  for (const k of ["region", "flex", "depart", "return", "from_date", "to_date", "nights", "adults", "children", "cabin", "currency", ...Object.keys(EXTRAS)]) p[k] = F[k].value;
  return p;
}
$$(".tabs button").forEach(b => b.addEventListener("click", () => { mode = b.dataset.mode; layout(); }));
form.addEventListener("change", layout);
$("#swap").addEventListener("click", () => { const a = origin.get(); origin.set(destination.get()); destination.set(a); });
F.depart.addEventListener("change", () => {
  if (F.depart.value && F.return.value < F.depart.value) F.return.value = ahead(7, local(F.depart.value));
});
form.addEventListener("submit", e => { e.preventDefault(); search(); });

async function search(fresh = false) {
  const p = read(), mine = ++running, started = Date.now();
  show($("#ferror"));
  $("#go").disabled = true;
  results.hidden = false;
  const status = h("p", { class: "muted" }, "Asking Google Flights…");
  results.replaceChildren(status);
  const timer = setInterval(() => { status.textContent = `Asking Google Flights… ${Math.round((Date.now() - started) / 1000)} s`; }, 1000);
  try {
    const d = await api("api/search", { ...p, fresh });
    if (mine === running) ({ flights: drawFlights, dates: drawDates, explore: drawPlaces })[d.query.mode](d);
  } catch (e) {
    if (mine === running) { results.hidden = true; show($("#ferror"), e.message); }
  } finally {
    clearInterval(timer);
    if (mine === running) $("#go").disabled = false;
  }
}
function searchFor(q, changes) {   // open a day or place as a normal flight search
  fill({ ...q, ...changes, mode: "flights" });
  search();
  results.scrollIntoView({ behavior: "smooth", block: "start" });
}

// --- results -------------------------------------------------------------------------------------------------------
const outside = (url, text) => h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, text);
function heading(d, title, extra) {
  const t = new Date(d.at * 1000).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  return [h("div", { class: "head" }, h("div", {}, h("h2", {}, title),
    h("p", { class: "muted" }, `Prices from ${t}. `, d.cached ? h("a", { href: "#", onclick: e => { e.preventDefault(); search(true); } }, "Check again") : "")), extra),
    d.note ? h("p", { class: "muted" }, d.note) : ""].flat().filter(Boolean);
}
const badge = n => n == null ? "" : h("span", { class: "badge" + (n ? " change" : "") }, stopsText(n));
const people = q => { const n = q.adults + q.children; return n > 1 ? ` for ${n} people` : ""; };
const route = q => `${q.origin.join(", ")} → ${q.destination.join(", ")}`;

function drawFlights(d) {
  const q = d.query, list = h("div");
  const sorts = {
    price: ["Cheapest first", f => f.price ?? 1e12],
    time: ["Shortest first", f => f.parts.reduce((n, x) => n + x.minutes, 0)],
    early: ["Earliest first", f => Date.parse(f.parts[0].dep)],
  };
  const pick = h("select", { "aria-label": "Order", onchange: () => draw() }, Object.entries(sorts).map(([k, v]) => h("option", { value: k }, v[0])));
  const way = x => {
    const days = Math.round((local(x.arr.slice(0, 10)) - local(x.dep.slice(0, 10))) / 864e5);
    return h("div", { class: "way" }, h("b", {}, `${x.dep.slice(11, 16)} ${x.from} – ${x.arr.slice(11, 16)} ${x.to}`), days ? ` +${days} d` : "",
      h("div", { class: "muted" }, [dayText(x.dep.slice(0, 10)), x.airlines.join(", "), duration(x.minutes),
        x.self_transfer ? "change on your own" : ""].filter(Boolean).join(" · "), " ", badge(x.stops)));
  };
  function draw() {
    const key = sorts[pick.value][1];
    const low = Math.min(...d.flights.map(f => f.price ?? 1e12));
    list.replaceChildren(...[...d.flights].sort((a, b) => key(a) - key(b)).map(f => h("div", { class: "row" + (f.price === low ? " best" : "") },
      h("div", {}, f.parts.map(way)),
      h("div", { class: "price" }, h("b", {}, money(f.price, f.currency)), outside(f.link, "Book")),
      h("details", {}, h("summary", {}, "Flight details"), h("ul", {}, f.parts.flatMap(x => x.legs).map(l =>
        h("li", {}, `${l.number}, ${l.airline}: ${l.from} ${l.dep.slice(11, 16)} – ${l.to} ${l.arr.slice(11, 16)}, ${dayText(l.dep.slice(0, 10))}${l.aircraft ? ", " + l.aircraft : ""}`)))))));
  }
  draw();
  results.replaceChildren(...heading(d, `${route(q)}, ${span(q.depart, q.return)}`, d.flights.length ? pick : null),
    d.flights.length ? h("p", { class: "muted" }, `${d.flights.length} ${d.flights.length === 1 ? "result" : "results"}, total price${people(q)}`) : "", list,
    h("p", {}, outside(d.link, "Open this search in Google Flights")));
}

function drawDates(d) {
  const q = d.query, rows = d.dates;
  if (!rows.length) return results.replaceChildren(...heading(d, route(q)));
  const low = rows.reduce((a, b) => b.price < a.price ? b : a), top = Math.max(...rows.map(r => r.price));
  const step = [1, 2, 5].flatMap(m => [0, 1, 2, 3, 4, 5, 6].map(e => m * 10 ** e)).sort((a, b) => a - b).find(s => top / s <= 4);
  const max = Math.ceil(top / step) * step, ticks = [];
  for (let v = 0; v <= max; v += step) ticks.push(v);
  const byDay = Object.fromEntries(rows.map(r => [r.date, r])), days = [];
  for (let s = q.from_date; s <= q.to_date; s = ahead(1, local(s))) days.push(s);

  const readout = h("div", { class: "readout" });
  let chosen = low;
  const tell = r => readout.replaceChildren(
    h("div", {}, h("b", {}, money(r.price, r.currency)), ` ${span(r.date, r.return)}`, r.price === low.price ? h("span", { class: "muted" }, " · cheapest") : ""),
    h("button", { type: "button", class: "primary", onclick: () => searchFor(q, { depart: r.date, return: r.return }) }, "See flights"));
  const plot = h("div", { class: "plot" });
  for (const v of ticks.slice(1)) { const line = h("i"); line.style.bottom = `${v / max * 100}%`; plot.append(line); }
  for (const s of days) {
    const r = byDay[s];
    if (!r) { plot.append(h("div", { class: "col", title: `${dayText(s)}: no price` })); continue; }
    const bar = h("span"); bar.style.height = `${r.price / max * 100}%`;
    plot.append(h("button", { type: "button", class: "col" + (r.price === low.price ? " low" : ""), "aria-pressed": String(r === chosen),
      "aria-label": `${span(r.date, r.return)}, ${money(r.price, r.currency)}`,
      onmouseenter: () => tell(r), onmouseleave: () => tell(chosen), onfocus: () => tell(r), onblur: () => tell(chosen),
      onclick: e => { chosen = r; plot.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(b === e.currentTarget))); tell(r); } }, bar));
  }
  const y = h("div", { class: "yaxis", "aria-hidden": "true" }, ticks.map(v => { const t = h("span", {}, money(v, low.currency)); t.style.bottom = `${v / max * 100}%`; return t; }));
  const every = days.length > 10 ? 7 : days.length > 5 ? 2 : 1;
  const x = h("div", { class: "xaxis", "aria-hidden": "true" }, days.map((s, i) => h("span", {}, i % every || (i && days.length - i < 3 && every === 7) ? "" : dayText(s, { day: "numeric", month: "short" }))));
  plot.style.minWidth = x.style.minWidth = `${days.length * 14 - 2}px`;   // 12px bars, 2px gaps
  tell(chosen);
  results.replaceChildren(...heading(d, `${route(q)}${q.nights ? `, ${q.nights} ${q.nights === 1 ? "night" : "nights"}` : ", one way"}`),
    h("p", { class: "muted" }, `Lowest price by departure day, total${people(q)}. Tap a day to choose it.`), readout,
    h("div", { class: "chart" }, y, h("div", { class: "scroll" }, plot, x)),
    h("details", {}, h("summary", {}, "Show as a table, cheapest first"), h("table", {},
      h("tr", {}, h("th", {}, "Dates"), h("th", { class: "n" }, "Price"), h("th", {})),
      [...rows].sort((a, b) => a.price - b.price).map(r => h("tr", {}, h("td", {}, span(r.date, r.return)),
        h("td", { class: "n" }, money(r.price, r.currency)), h("td", { class: "n" }, outside(r.link, "Google Flights")))))));
  const bar = plot.querySelector("[aria-pressed=true]"), box = plot.parentElement;   // on a phone it may be off to the side
  box.scrollLeft = bar.offsetLeft - box.clientWidth / 2;
}

function drawPlaces(d) {
  const q = d.query, codes = c => c.map(cityOf).join(", ");
  const around = p => {   // look two weeks either side for a day that does have flights
    const first = ahead(-14, local(q.depart)), today = iso(new Date());
    const nights = q.return ? Math.round((local(q.return) - local(q.depart)) / 864e5) : 7;
    fill({ ...q, mode: "dates", destination: p.airports, from_date: first < today ? today : first, to_date: ahead(14, local(q.depart)), nights: Math.min(60, Math.max(1, nights)) });
    search();
    results.scrollIntoView({ behavior: "smooth", block: "start" });
  };
  const all = q.region === "DIRECT" || q.flex > 0, low = d.places[0]?.price;
  const where = p => { const c = p.country || airport(p.airport)?.country; return c && c !== (p.name || cityOf(p.airport)) ? c : ""; };
  const open = (p, day = p) => searchFor(q, { origin: [day.from], destination: [day.airport], depart: day.depart, return: day.return });
  const strip = p => h("div", { class: "days" }, d.days.map(s => {   // one cell per departure day
    const x = p.days.find(o => o.depart === s), name = dayText(s, { weekday: "short", day: "numeric" });
    return x ? h("button", { type: "button", class: "day" + (x.price === p.price ? " low" : ""), "aria-label": `${span(x.depart, x.return)}, ${money(x.price, p.currency)}`,
      onclick: () => open(p, x) }, name, h("b", {}, money(x.price, p.currency))) : h("span", { class: "day" }, name, h("b", { "aria-label": "no flight found" }, "–"));
  }));
  const when = q.flex ? (d.days.length > 1 ? `leaving ${span(d.days[0], d.days.at(-1))}` : `leaving ${dayText(d.days[0])}`) : "on exactly these dates";
  const nights = q.return ? Math.round((local(q.return) - local(q.depart)) / 864e5) : 0;
  const title = q.flex ? `From ${q.origin.join(", ")}, ${dayText(q.depart)} ± ${q.flex} ${q.flex === 1 ? "day" : "days"}, ${q.return ? `${nights} ${nights === 1 ? "night" : "nights"}` : "one way"}`
    : `From ${q.origin.join(", ")}, ${span(q.depart, q.return)}`;
  results.replaceChildren(...heading(d, title),
    h("p", { class: "muted" }, `${d.places.length} of ${d.checked} ${q.region === "OWN" && q.flex ? "places have direct flights" : all ? "places with direct flights have them" : "places have flights"} ${when}${d.places.length ? `. Cheapest first, total price${people(q)}` : ""}.`),
    q.flex ? "" : h("p", {}, h("button", { type: "button", class: "soft", onclick: () => { fill({ ...q, flex: 3 }); search(); } }, "Look 3 days either side"),
      q.region === "DIRECT" ? "" : h("span", { class: "muted" }, " direct flights only")),
    ...d.places.map(p => h("div", { class: "row" + (p.price === low ? " best" : "") },
      h("div", {}, h("b", {}, p.name || cityOf(p.airport)), where(p) ? `, ${where(p)}` : "",
        h("div", { class: "muted" }, [`${p.from} → ${p.airport}`, p.airline, duration(p.minutes)].filter(Boolean).join(" · "), " ", badge(p.stops)),
        q.flex ? h("div", { class: "when" }, span(p.depart, p.return)) : ""),
      h("div", { class: "price" }, h("b", {}, money(p.price, p.currency)), h("button", { type: "button", onclick: () => open(p) }, "See flights")),
      p.days && d.days.length > 1 ? strip(p) : "")),
    d.missing.length ? h("details", { open: d.places.length < 5 }, h("summary", {}, q.region !== "OWN" && all ? `${d.missing.length} places with direct flights on other days` : `${d.missing.length} places without flights on these dates`),
      h("p", { class: "muted" }, "Tap one to find its cheapest day within two weeks of your date."),
      h("div", { class: "missing" }, d.missing.map(p => h("button", { type: "button", onclick: () => around(p) }, p.name || codes(p.airports))))) : "");
}

// --- settings and saved searches -----------------------------------------------------------------------------------
function chrome() {
  $("#open-settings").textContent = `Home: ${state.settings.home.join(", ")}`;
  const nav = $("#saved");
  nav.hidden = !state.searches.length;
  nav.replaceChildren(...state.searches.map(s => h("div", { class: "saved" },
    h("button", { type: "button", onclick: () => { fill(s.params); search(); } }, s.name),
    h("button", { type: "button", "aria-label": `Delete saved search ${s.name}`, onclick: async () => {
      if (!confirm(`Delete the saved search "${s.name}"?`)) return;
      try { state = await api("api/saved/delete", { id: s.id }); chrome(); } catch (e) { show($("#ferror"), e.message); }
    } }, "×"))));
}
$$("[data-close]").forEach(b => b.addEventListener("click", () => b.closest("dialog").close()));
$("#open-settings").addEventListener("click", () => {
  if (!state) return;
  const E = $("#sform").elements;
  home.set(state.settings.home);
  for (const k of ["currency", "cabin", "adults", "children"]) E[k].value = state.settings[k];
  show($("#serror"));
  $("#settings").showModal();
});
$("#sform").addEventListener("submit", async e => {
  e.preventDefault();
  const E = e.target.elements, before = state.settings, now = read();
  try {
    state = await api("api/settings", { home: home.get(), currency: E.currency.value, cabin: E.cabin.value, adults: E.adults.value, children: E.children.value });
  } catch (err) { return show($("#serror"), err.message); }
  // Carry new defaults into the form where it still showed the old ones.
  if (now.origin.join() === before.home.join()) now.origin = state.settings.home;
  for (const k of ["currency", "cabin", "adults", "children"]) if (String(now[k]) === String(before[k])) now[k] = state.settings[k];
  fill(now); chrome();
  $("#settings").close();
});
$("#save").addEventListener("click", () => {
  const p = read(), to = p.mode === "explore" ? F.region.selectedOptions[0].text : p.destination.join(", ");
  $("#nform").elements.name.value = `${p.origin.join(", ")} → ${to}`.slice(0, 60);
  show($("#nerror"));
  $("#savebox").showModal();
  $("#nform").elements.name.select();
});
$("#nform").addEventListener("submit", async e => {
  e.preventDefault();
  try { state = await api("api/saved/save", { name: e.target.elements.name.value, params: read() }); }
  catch (err) { return show($("#nerror"), err.message); }
  chrome();
  $("#savebox").close();
});

(async () => {
  try {
    const [s, list] = await Promise.all([api("api/state"), api("airports.json")]);
    airports = list.map(([code, name, city, country, size, more]) => ({ code, name, city, country, size, fname: fold(name), fcity: fold(city), fcountry: fold(country), fmore: fold(more) }));
    state = s;
    fill({ origin: s.settings.home });
    chrome();
  } catch (e) { show($("#ferror"), e.message); $("#go").disabled = true; }
})();
