"use strict";

const $ = (sel, el = document) => el.querySelector(sel);
const kr = (v) => `${Math.round(v).toLocaleString("sv-SE")} kr`;
const deg = (v, d = 1) => (v == null ? "–" : `${v.toFixed(d).replace(".", ",")}°`);
const num = (v, d = 0) => v.toLocaleString("sv-SE", { maximumFractionDigits: d, minimumFractionDigits: d });

async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  };
  const r = await fetch(`api/${path}`, opts);
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail || msg; } catch (_) { /* ignore */ }
    throw new Error(msg);
  }
  return r.json();
}

/* ---------- flikar ---------- */
const tabs = document.querySelectorAll(".tabs button");
function show(tab) {
  tabs.forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === tab)));
  document.querySelectorAll(".view").forEach((v) => { v.hidden = v.id !== tab; });
  if (tab === "home") loadHome();
  if (tab === "rooms") loadRooms();
  if (tab === "settings") loadSetup();
  history.replaceState(null, "", `#${tab}`);
}
tabs.forEach((b) => b.addEventListener("click", () => show(b.dataset.tab)));

/* ---------- hem ---------- */
const LEVEL_TEXT = {
  1: "Termostaterna står där du själv ställt dem.",
  2: "Rummen hålls på lägsta temperatur du godkänt. Värmekurvan sänks så långt det går.",
  3: "Värmer när elen är billig och låter huset svalna lite när den är dyr. Pausar varmvattnet under dyra timmar om värmepumpen har en EXT-ingång. Kräver kvarts- eller timpris.",
};

let overview = null;

async function loadHome() {
  try {
    overview = await api("overview");
  } catch (e) {
    $("#notice").innerHTML = `<p class="notice">Kunde inte nå hemopt: ${e.message}</p>`;
    return;
  }
  renderNotice(overview);
  renderHero(overview);
  renderLevels(overview);
  renderChart(overview.plan);
  renderTips(overview.tips);
  renderEvents(overview.events);
}

function renderNotice(o) {
  const el = $("#notice");
  if (!o.ready) {
    el.innerHTML = `<p class="notice">Några inställningar saknas (${o.missing.join(", ")}).
      <button class="btn" type="button" id="go-setup">Gör klart</button></p>`;
    $("#go-setup").onclick = () => show("settings");
  } else if (!o.ha_online) {
    el.innerHTML = `<p class="notice">Får ingen kontakt med Home Assistant just nu.</p>`;
  } else {
    el.innerHTML = "";
  }
}

function renderHero(o) {
  const L = o.summary.levels;
  const active = o.level;
  const base = L[1];
  const days = L[active].days;
  const label = $("#hero-label");
  const value = $("#hero-value");
  const sub = $("#hero-sub");
  value.className = "big";
  if (!days) {
    label.textContent = "Kom igång";
    value.textContent = "Samlar data";
    sub.textContent = "Efter ett par dygn ser du här vad varje nivå kostar.";
  } else if (active === 1) {
    const best = [2, 3].reduce((a, b) => (L[b].d30_cost < L[a].d30_cost ? b : a), 2);
    const save = base.d30_cost - L[best].d30_cost;
    label.textContent = "Du hade kunnat spara";
    value.textContent = save > 0 ? kr(save) : "0 kr";
    if (save > 0) value.classList.add("good");
    sub.textContent = `de senaste ${days} dygnen med ”${L[best].name}”.`;
  } else {
    const month = base.month_cost - L[active].month_cost;
    label.textContent = "Sparat denna månad";
    value.textContent = kr(Math.max(month, 0));
    if (month > 0) value.classList.add("good");
    sub.textContent = `jämfört med ingen styrning. Senaste 30 dygnen: ${kr(base.d30_cost - L[active].d30_cost)}.`;
  }
  const n = o.now;
  const pills = [];
  if (n.indoor != null) pills.push(`<span class="pill">Inne ${deg(n.indoor)}</span>`);
  if (n.outdoor != null) pills.push(`<span class="pill">Ute ${deg(n.outdoor)}</span>`);
  if (n.price != null) {
    pills.push(`<span class="pill ${n.price_word}">El ${num(n.price, 2)} kr/kWh · ${n.price_word}</span>`);
  }
  $("#now").innerHTML = pills.join("");
}

function renderLevels(o) {
  const L = o.summary.levels;
  const wrap = $("#levels");
  wrap.innerHTML = "";
  const withData = [1, 2, 3].filter((l) => L[l].days > 0);
  const best = withData.length ? withData.reduce((a, b) => (L[b].d30_cost < L[a].d30_cost ? b : a)) : null;
  for (const lvl of [1, 2, 3]) {
    const d = L[lvl];
    const node = $("#tpl-level").content.firstElementChild.cloneNode(true);
    node.setAttribute("aria-pressed", String(o.level === lvl));
    $(".level-name", node).textContent = `${lvl}. ${d.name}`;
    $(".level-desc", node).textContent = LEVEL_TEXT[lvl];
    const badge = $(".badge", node);
    if (o.level === lvl) badge.textContent = "Aktiv";
    else if (best === lvl && lvl !== 1) { badge.textContent = "Billigast"; badge.classList.add("best"); }
    if (d.days) {
      $(".cost", node).textContent = kr(d.d30_cost);
      const diff = L[1].d30_cost - d.d30_cost;
      const de = $(".diff", node);
      de.textContent = lvl === 1 ? "–" : `${diff >= 0 ? "−" : "+"}${kr(Math.abs(diff))}`;
      if (lvl !== 1) de.classList.add(diff >= 0 ? "good" : "bad");
      $(".kwh", node).textContent = `${num(d.d30_kwh)} kWh`;
    } else {
      $(".level-figs", node).innerHTML = `<span class="muted">Ingen data än</span>`;
    }
    if (lvl === 3 && o.contract === "daily") {
      $(".level-note", node).textContent = "Du har dygnspris idag. Kostnaden ovan gäller med kvartspris.";
    }
    if (d.d30_cold > 2 && lvl === 1) {
      $(".level-note", node).textContent = `Rummen var under din lägsta temperatur ${num(d.d30_cold)} gradtimmar.`;
    }
    node.disabled = !o.ready && lvl > 1;
    node.addEventListener("click", async () => {
      if (o.level === lvl) return;
      try {
        await api("level", { level: lvl });
        loadHome();
      } catch (e) { alertInline(e.message); }
    });
    wrap.appendChild(node);
  }
}

function alertInline(msg) {
  $("#notice").innerHTML = `<p class="notice">${msg}</p>`;
}

function renderChart(plan) {
  const svg = $("#chart");
  if (!plan || !plan.hours.length) {
    svg.innerHTML = `<text x="320" y="110" text-anchor="middle">Planen räknas fram…</text>`;
    return;
  }
  const W = 640, H = 220, padL = 34, padR = 40, bottom = 26;
  // Övre zon: innetemperatur. Nedre zon: elpris.
  const tTop = 10, tBot = 78, top = 96;
  const hrs = plan.hours;
  const n = hrs.length;
  const bw = (W - padL - padR) / n;
  const prices = hrs.map((h) => h.price);
  const pmax = Math.max(...prices) * 1.1 || 1;
  const sorted = [...prices].sort((a, b) => a - b);
  const q1 = sorted[Math.floor(n / 4)], q3 = sorted[Math.floor((3 * n) / 4)];
  const temps = hrs.map((h) => h.temp).filter((t) => t != null);
  const tmin = Math.min(plan.band.lo, ...temps) - 0.3;
  const tmax = Math.max(plan.band.hi, ...temps) + 0.3;
  const y = (p) => top + (H - top - bottom) * (1 - p / pmax);
  const ty = (t) => tTop + (tBot - tTop) * (1 - (t - tmin) / (tmax - tmin));
  let out = "";
  out += `<rect class="band" x="${padL}" width="${W - padL - padR}" y="${ty(plan.band.hi)}" height="${ty(plan.band.lo) - ty(plan.band.hi)}" rx="4"/>`;
  hrs.forEach((h, i) => {
    const cls = h.price <= q1 ? "billig" : h.price >= q3 ? "dyr" : "normal";
    const x = padL + i * bw + 1.5;
    out += `<rect class="bar-${cls}${h.forecast ? " forecast" : ""}" x="${x}" y="${y(h.price)}" width="${bw - 3}" height="${H - bottom - y(h.price)}" rx="2"/>`;
    if (i % 3 === 0) out += `<text x="${x + bw / 2}" y="${H - 8}" text-anchor="middle">${h.t}</text>`;
  });
  const pts = hrs.map((h, i) => (h.temp == null ? null : `${padL + i * bw + bw / 2},${ty(h.temp)}`)).filter(Boolean);
  out += `<polyline class="tline" points="${pts.join(" ")}"/>`;
  out += `<line class="grid" x1="${padL}" x2="${W - padR}" y1="${H - bottom}" y2="${H - bottom}"/>`;
  out += `<text x="${padL - 6}" y="${y(pmax / 1.1) + 4}" text-anchor="end">${num(pmax / 1.1, 1)}</text>`;
  out += `<text x="${padL - 6}" y="${H - bottom}" text-anchor="end">kr</text>`;
  out += `<text x="${W - padR + 6}" y="${ty(plan.band.hi) + 4}">${deg(plan.band.hi)}</text>`;
  out += `<text x="${W - padR + 6}" y="${ty(plan.band.lo) + 4}">${deg(plan.band.lo)}</text>`;
  svg.innerHTML = out;
}

function renderTips(tips) {
  $("#tips").innerHTML = tips.length
    ? `<h2>Tips</h2>${tips.map((t) => `<div class="card tip"><b>${t.title}</b><p>${t.text}</p></div>`).join("")}`
    : "";
}

function renderEvents(events) {
  const fmt = (ts) => new Date(ts * 1000).toLocaleString("sv-SE", { weekday: "short", hour: "2-digit", minute: "2-digit" });
  $("#events").innerHTML = events.length
    ? events.map((e) => `<li><time>${fmt(e.ts)}</time><span>${e.text}</span></li>`).join("")
    : `<li><span class="muted">Inget ännu.</span></li>`;
}

/* ---------- rum ---------- */
async function loadRooms() {
  const { rooms, flex_names: names } = await api("rooms");
  const list = $("#room-list");
  list.innerHTML = "";
  for (const r of rooms) {
    const el = document.createElement("article");
    el.className = `card room${r.enabled ? "" : " off"}`;
    el.innerHTML = `
      <div>
        <div class="room-name">${r.name}</div>
        <div class="room-meta"><span class="dot ${r.heating ? "on" : ""}"></span>
          ${r.current != null ? `Just nu ${deg(r.current)}` : "Ingen mätning"}${r.heating ? " · värmer" : ""}</div>
      </div>
      <div class="stepper">
        <button class="round" data-d="-0.5" aria-label="Sänk">−</button>
        <output>${deg(r.target)}</output>
        <button class="round" data-d="0.5" aria-label="Höj">+</button>
      </div>
      <div class="seg">
        <span class="seg-label">Får variera</span>
        <span class="segmented">${[0, 1, 2].map((f) =>
          `<button data-f="${f}" aria-pressed="${r.flex === f}">${names[f]}</button>`).join("")}</span>
        <span class="range">${r.flex ? `${deg(r.band[0])} – ${deg(r.band[1])}` : `håll ${deg(r.target)}`}</span>
      </div>`;
    el.querySelectorAll("[data-d]").forEach((b) => b.addEventListener("click", async () => {
      await api(`rooms/${r.key}`, { target: r.target + Number(b.dataset.d) });
      loadRooms();
    }));
    el.querySelectorAll("[data-f]").forEach((b) => b.addEventListener("click", async () => {
      await api(`rooms/${r.key}`, { flex: Number(b.dataset.f) });
      loadRooms();
    }));
    list.appendChild(el);
  }
  if (!rooms.length) list.innerHTML = `<p class="hint">Inga rum ännu. Lägg till dem under Inställningar.</p>`;
}

/* ---------- inställningar ---------- */
let setup = null, found = null, step = 0;
const EXT = { none: "Används inte", dhw: "Blockerar varmvatten", heat: "Blockerar värme" };
/* Sparade portar plus nyupptäckta. */
function extPorts(s) {
  const have = new Map(s.heat_pump.ext_ports.map((p) => [p.entity, p]));
  for (const e of (found && found.ext) || []) {
    if (!have.has(e.entity_id)) have.set(e.entity_id, { entity: e.entity_id, name: e.name, function: "none" });
  }
  return [...have.values()];
}
const STEPS = ["Elavtal", "Mätning", "Rum", "Värmepump"];
const AREAS = ["SE1", "SE2", "SE3", "SE4"];

async function loadSetup() {
  setup = await api("setup");
  step = setup.done ? -1 : 0;
  renderSetup();
}

function option(list, value, empty) {
  const opts = list.map((e) => `<option value="${e.entity_id}" ${e.entity_id === value ? "selected" : ""}>${e.name}</option>`);
  if (empty) opts.unshift(`<option value="">${empty}</option>`);
  return opts.join("");
}

async function ensureFound() {
  if (!found) found = await api("discover");
  return found;
}

async function renderSetup() {
  const el = $("#setup");
  if (step === -1) {
    const s = setup;
    const contract = { daily: "Dygnspris", hourly: "Timpris", quarterly: "Kvartspris" }[s.price.contract];
    el.innerHTML = `
      <article class="card">
        <ul class="summary-list">
          <li><span>Elområde och avtal</span><span>${s.price.area} · ${contract}</span></li>
          <li><span>Avgifter per kWh</span><span>${num(s.price.adders_ore)} öre</span></li>
          <li><span>Elmätare</span><span>${s.total_power_entity || "–"}</span></li>
          <li><span>Utetemperatur</span><span>${s.outdoor_entity || s.weather_entity || "–"}</span></li>
          <li><span>Rum</span><span>${s.rooms.filter((r) => r.enabled).length} st</span></li>
          <li><span>Värmepumpens mätare</span><span>${s.heat_pump.heating_kwh_entities.length ? '<span class="ok">Ja</span>' : "Nej, uppskattas"}</span></li>
          <li><span>Finjustera värmekurvan</span><span>${!s.heat_pump.curve_entity ? "Nej" : overview?.model?.curve_ok === false ? "Ingen effekt" : '<span class="ok">Ja</span>'}</span></li>
          ${s.heat_pump.ext_ports.map((p) => `<li><span>${p.name || p.entity}</span><span>${EXT[p.function]}</span></li>`).join("")}
        </ul>
        <div class="actions"><span></span><button class="btn primary" id="edit">Ändra</button></div>
      </article>`;
    $("#edit").onclick = () => { step = 0; renderSetup(); };
    return;
  }
  await ensureFound();
  const s = setup;
  const bar = `<div class="steps">${STEPS.map((_, i) => `<span class="${i <= step ? "done" : ""}"></span>`).join("")}</div>`;
  let body = "";
  if (step === 0) {
    body = `
      <label class="field"><span>Elområde</span>
        <select id="area">${AREAS.map((a) => `<option ${a === s.price.area ? "selected" : ""}>${a}</option>`).join("")}</select>
        <small>Står på elräkningen. Stockholm och Göteborg ligger i SE3.</small></label>
      <div class="field"><span>Hur betalar du elen?</span>
        <div class="choices">
          ${[["daily", "Dygnspris", "Samma pris hela dygnet (vanligt rörligt avtal)"],
             ["hourly", "Timpris", "Priset ändras varje timme"],
             ["quarterly", "Kvartspris", "Priset ändras var 15:e minut"]].map(([v, t, d]) =>
            `<label class="choice"><input type="radio" name="contract" value="${v}" ${s.price.contract === v ? "checked" : ""}>
              <span>${t}<small>${d}</small></span></label>`).join("")}
        </div></div>
      <label class="field"><span>Avgifter och skatt per kWh (öre)</span>
        <input type="number" id="adders" step="1" min="0" value="${s.price.adders_ore}">
        <small>Allt utöver spotpriset: påslag, energiskatt, överföring och moms. Runt 100–120 öre för de flesta.</small></label>`;
  } else if (step === 1) {
    body = `
      <label class="field"><span>Husets elmätare</span>
        <select id="power">${option(found.power, s.total_power_entity, "Välj…")}</select>
        <small>Mäter hela husets förbrukning, till exempel HomeWizard P1.</small></label>
      <label class="field"><span>Utetemperatur</span>
        <select id="outdoor">${option(found.outdoor.length ? found.outdoor : found.temperatures, s.outdoor_entity, "Använd väderprognosen")}</select></label>
      <label class="field"><span>Väderprognos</span>
        <select id="weather">${option(found.weather, s.weather_entity, "Ingen")}</select>
        <small>Gör att hemopt kan förbereda huset inför kalla dagar.</small></label>`;
  } else if (step === 2) {
    const known = new Map(s.rooms.map((r) => [r.climate_entity, r]));
    body = `<div class="field"><span>Vilka termostater ska hemopt styra?</span>
      <div class="choices">${found.thermostats.map((t) => {
        const r = known.get(t.entity_id);
        const on = r ? r.enabled : !s.rooms.length;
        return `<label class="choice"><input type="checkbox" data-e="${t.entity_id}" ${on ? "checked" : ""}>
          <span>${r ? r.name : t.name}<small>Just nu ${deg(t.current)}, inställd ${deg(t.target)}</small></span></label>`;
      }).join("") || '<p class="hint">Hittade inga termostater i Home Assistant.</p>'}</div></div>`;
  } else {
    const energy = found.energy;
    const sel = (list, key) => energy.map((e) =>
      `<label class="choice"><input type="checkbox" data-k="${key}" value="${e.entity_id}" ${list.includes(e.entity_id) ? "checked" : ""}>
        <span>${e.name}</span></label>`).join("");
    body = `
      <p class="hint">Frivilligt. Med värmepumpens egna elmätare blir beräkningarna säkrare. Utan dem uppskattas värmen ur husets totala förbrukning.</p>
      <details class="field" ${s.heat_pump.heating_kwh_entities.length ? "open" : ""}><summary><b>Elmätare för uppvärmning</b></summary>
        <div class="choices">${sel(s.heat_pump.heating_kwh_entities, "heating_kwh_entities") || '<p class="hint">Inga energimätare hittades.</p>'}</div></details>
      <details class="field"><summary><b>Elmätare för varmvatten</b></summary>
        <div class="choices">${sel(s.heat_pump.hot_water_kwh_entities, "hot_water_kwh_entities")}</div></details>
      <label class="field"><span>Finjustering av värmekurvan</span>
        <select id="curve">${option(found.curve, s.heat_pump.curve_entity, "Rör inte värmekurvan")}</select>
        <small>På nivå 2 och 3 sänks kurvan högst ${num(s.heat_pump.curve_max_step, 1)} grad per dygn, och bara när alla rum håller sin temperatur.</small></label>
      ${extPorts(s).map((p, i) => `<label class="field"><span>${p.name || p.entity}</span>
        <select data-ext="${i}">${Object.entries(EXT).map(([k, v]) => `<option value="${k}" ${p.function === k ? "selected" : ""}>${v}</option>`).join("")}</select>
        <small>Välj samma som ingången är inställd på i värmepumpen. Används bara på nivå 3, i högst några timmar åt gången.</small></label>`).join("")}`;
  }
  el.innerHTML = `<article class="card">
    <p class="eyebrow">Steg ${step + 1} av ${STEPS.length}</p><h2 style="margin-top:0">${STEPS[step]}</h2>${bar}${body}
    <div class="actions">
      <button class="btn" id="back">${step === 0 ? (setup.done ? "Avbryt" : "") : "Tillbaka"}</button>
      <button class="btn primary" id="next">${step === STEPS.length - 1 ? "Spara" : "Nästa"}</button>
    </div></article>`;
  if (step === 0 && !setup.done) $("#back").style.visibility = "hidden";
  $("#back").onclick = () => { collect(); step = step === 0 ? -1 : step - 1; renderSetup(); };
  $("#next").onclick = async () => {
    collect();
    if (step < STEPS.length - 1) { step += 1; renderSetup(); return; }
    const res = await api("setup", setup);
    setup = await api("setup");
    step = -1;
    renderSetup();
    if (res.missing.length) {
      $("#setup").insertAdjacentHTML("afterbegin", `<p class="notice">Saknas fortfarande: ${res.missing.join(", ")}</p>`);
    }
  };
}

function collect() {
  const s = setup;
  if (step === 0) {
    s.price.area = $("#area").value;
    s.price.contract = $('input[name="contract"]:checked').value;
    s.price.adders_ore = Number($("#adders").value) || 0;
  } else if (step === 1) {
    s.total_power_entity = $("#power").value || null;
    s.outdoor_entity = $("#outdoor").value || null;
    s.weather_entity = $("#weather").value || null;
  } else if (step === 2) {
    const sug = new Map(found.suggestion.rooms.map((r) => [r.climate_entity, r]));
    document.querySelectorAll("[data-e]").forEach((cb) => {
      const eid = cb.dataset.e;
      let r = s.rooms.find((x) => x.climate_entity === eid);
      if (!r && cb.checked) { r = sug.get(eid); s.rooms.push(r); }
      if (r) r.enabled = cb.checked;
    });
  } else if (step === 3) {
    for (const key of ["heating_kwh_entities", "hot_water_kwh_entities"]) {
      s.heat_pump[key] = [...document.querySelectorAll(`[data-k="${key}"]:checked`)].map((c) => c.value);
    }
    s.heat_pump.curve_entity = $("#curve").value || null;
    const ports = extPorts(s);
    document.querySelectorAll("[data-ext]").forEach((el) => { ports[Number(el.dataset.ext)].function = el.value; });
    s.heat_pump.ext_ports = ports;
  }
}

/* ---------- start ---------- */
const TABS = ["home", "rooms", "settings"];
const fromHash = () => (TABS.includes(location.hash.slice(1)) ? location.hash.slice(1) : "home");
window.addEventListener("hashchange", () => show(fromHash()));
show(fromHash());
setInterval(() => { if (!$("#home").hidden) loadHome(); }, 60000);
