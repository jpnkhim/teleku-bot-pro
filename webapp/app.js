"use strict";
/* TeleKu Pro Mini App — tanpa framework/build step.
   Auth: initData Telegram dikirim sebagai header X-Telegram-Init-Data
   ke /api/* (divalidasi HMAC di server). Semua data dari API dirender
   lewat textContent — tidak pernah innerHTML — jadi nama/username
   user tidak bisa menyuntikkan markup. */

var tg = (window.Telegram && window.Telegram.WebApp) || null;
/* Semua user tanpa limit: dashboard hanya menampilkan pemakaian. */

var state = {
  tab: "dashboard",
  cache: {},        /* tab -> payload terakhir */
  loading: {},      /* tab -> bool */
  loadingPromise: {}, /* tab -> promise muatan berjalan */
  meLoaded: false,
  donorPublic: null, /* null = belum diketahui dari /api/me */
};

/* ------------------------------------------------------------ util DOM */
function el(tag, className, text) {
  var node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}
function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}
function pick(obj, keys, fallback) {
  if (!obj || typeof obj !== "object") return fallback;
  for (var i = 0; i < keys.length; i++) {
    var v = obj[keys[i]];
    if (v !== undefined && v !== null && v !== "") return v;
  }
  return fallback;
}
function asList(payload, keys) {
  if (Array.isArray(payload)) return payload;
  if (payload && typeof payload === "object") {
    for (var i = 0; i < keys.length; i++) {
      if (Array.isArray(payload[keys[i]])) return payload[keys[i]];
    }
  }
  return [];
}
function fmtNumber(n) {
  var num = Number(n);
  if (!isFinite(num)) return "0";
  return num.toLocaleString("id-ID");
}
function fmtDate(value) {
  if (!value) return "";
  var d = new Date(value);
  if (isNaN(d.getTime())) return String(value);
  return d.toLocaleString("id-ID", {
    day: "numeric", month: "short", year: "numeric",
    hour: "2-digit", minute: "2-digit",
  });
}
function haptic(kind) {
  try {
    if (tg && tg.HapticFeedback) {
      if (kind === "ok" || kind === "success" || kind === "error") tg.HapticFeedback.notificationOccurred(kind === "error" ? "error" : "success");
      else tg.HapticFeedback.selectionChanged();
    }
  } catch (e) { /* haptik opsional */ }
}

/* ---------------------------------------------------------------- API */
function apiError(status, payload) {
  var msg = pick(payload, ["error", "message", "detail"], "");
  if (status === 401) msg = msg || "Sesi tidak valid. Buka dashboard ini dari dalam bot Telegram.";
  else if (status === 403) msg = msg || "Akun kamu sedang dibatasi. Hubungi admin bot.";
  else if (!msg) msg = "Server bermasalah (" + status + "). Coba lagi nanti.";
  var err = new Error(msg);
  err.status = status;
  return err;
}

function api(path, options) {
  options = options || {};
  var headers = { "Accept": "application/json" };
  if (tg && tg.initData) headers["X-Telegram-Init-Data"] = tg.initData;
  var init = { method: options.method || "GET", headers: headers };
  var controller = null;
  var abortTimer = null;
  if (typeof AbortController !== "undefined") {
    controller = new AbortController();
    init.signal = controller.signal;
    abortTimer = setTimeout(function () { controller.abort(); }, 15000);
  }
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(options.body);
  }
  return fetch(path, init).then(function (res) {
    if (abortTimer) clearTimeout(abortTimer);
    return res.text().then(function (text) {
      var payload = null;
      try { payload = text ? JSON.parse(text) : null; } catch (e) { payload = null; }
      if (!res.ok) throw apiError(res.status, payload);
      return payload || {};
    });
  }, function () {
    if (abortTimer) clearTimeout(abortTimer);
    throw new Error("Tidak bisa terhubung ke server. Periksa koneksi lalu coba lagi.");
  });
}

/* -------------------------------------------------------------- banner */
var bannerEl = document.getElementById("banner");
var bannerTextEl = document.getElementById("banner-text");
function showBanner(message) {
  bannerTextEl.textContent = message;
  bannerEl.hidden = false;
}
function hideBanner() { bannerEl.hidden = true; }
document.getElementById("banner-retry").addEventListener("click", function () {
  hideBanner();
  loadMe(true);
  loadTab(state.tab, true);
});

/* -------------------------------------------------------- state render */
function renderLoading(panel) {
  clear(panel);
  panel.appendChild(el("div", "skeleton"));
  panel.appendChild(el("div", "skeleton"));
  panel.appendChild(el("div", "skeleton"));
}
function renderEmpty(panel, title, text) {
  clear(panel);
  var box = el("div", "state-box");
  box.appendChild(el("p", "state-title", title));
  box.appendChild(el("p", null, text));
  panel.appendChild(box);
}
function badge(text, kind) {
  return el("span", "badge" + (kind ? " badge-" + kind : ""), text);
}
function statusBadge(status) {
  var s = String(status || "").toLowerCase();
  if (s === "aktif" || s === "active" || s === "succeeded" || s === "success" || s === "ok") {
    return badge(s === "aktif" || s === "active" ? "Aktif" : "Sukses", "ok");
  }
  if (s === "failed" || s === "error" || s === "banned" || s === "bermasalah") {
    return badge(s === "bermasalah" ? "Bermasalah" : "Gagal", "bad");
  }
  if (s === "queued" || s === "running" || s === "pending" || s === "flood_wait") {
    return badge(s === "flood_wait" ? "FloodWait" : (s === "running" ? "Berjalan" : "Antre"), "warn");
  }
  return badge(status || "-", null);
}

/* ----------------------------------------------------------- dashboard */
function statCard(value, label, kind) {
  var card = el("div", "stat-card" + (kind ? " is-" + kind : ""));
  card.appendChild(el("div", "stat-value", fmtNumber(value)));
  card.appendChild(el("div", "stat-label", label));
  return card;
}
function usageCard(title, used) {
  var card = el("div", "usage-card");
  var head = el("div", "usage-head");
  head.appendChild(el("strong", null, title));
  head.appendChild(el("span", null, fmtNumber(used) + " hari ini · tanpa limit"));
  card.appendChild(head);
  return card;
}
function renderDashboard(panel, data) {
  var stats = (data && (data.stats || data.dashboard)) || data || {};
  clear(panel);
  panel.appendChild(el("h2", "section-title", "Ringkasan akun"));
  var grid = el("div", "stat-grid");
  grid.appendChild(statCard(pick(stats, ["accounts_total", "total_accounts", "total"], 0), "Total akun", null));
  grid.appendChild(statCard(pick(stats, ["accounts_active", "active_accounts", "aktif"], 0), "Aktif", "ok"));
  var problem = Number(pick(stats, ["accounts_problem", "problem_accounts", "bermasalah"], 0));
  grid.appendChild(statCard(problem, "Bermasalah", problem > 0 ? "bad" : null));
  panel.appendChild(grid);

  panel.appendChild(el("h2", "section-title", "Pemakaian hari ini"));
  panel.appendChild(usageCard("Kirim pesan",
    pick(stats, ["send_today", "sends_today", "sent_today"], 0)));
  var joinUsed = pick(stats, ["join_today", "joins_today"], null);
  if (joinUsed !== null) {
    panel.appendChild(usageCard("Gabung grup", joinUsed));
  }
  panel.appendChild(el("p", "hint",
    "Semua fitur gratis dan tanpa limit untuk semua user."));
  var chartBox = el("div", "chart-box");
  panel.appendChild(el("h2", "section-title", "Statistik 7 hari"));
  panel.appendChild(chartBox);
  api("/api/stats?days=7").then(function (res) {
    if (document.contains(chartBox)) renderChart(chartBox, (res && res.stats) || {});
  }, function () {
    if (document.contains(chartBox)) {
      chartBox.appendChild(el("p", "hint", "Statistik belum tersedia."));
    }
  });
}
function renderChart(box, stats) {
  clear(box);
  ["send", "join"].forEach(function (metric) {
    var rows = stats[metric] || [];
    if (!rows.length) return;
    box.appendChild(el("p", "chart-title", metric === "send" ? "Kirim pesan" : "Gabung grup"));
    var max = Math.max.apply(null, rows.map(function (r) { return Number(r.amount) || 0; }).concat([1]));
    var chart = el("div", "bar-chart");
    rows.forEach(function (r) {
      var col = el("div", "bar-col");
      var bar = el("div", "bar");
      bar.style.height = Math.max(4, Math.round((Number(r.amount) || 0) / max * 100)) + "%";
      bar.title = String(r.day) + ": " + fmtNumber(r.amount);
      col.appendChild(el("span", "bar-value", fmtNumber(r.amount)));
      col.appendChild(bar);
      col.appendChild(el("span", "bar-label", String(r.day).slice(5)));
      chart.appendChild(col);
    });
    box.appendChild(chart);
  });
  if (!box.children.length) box.appendChild(el("p", "hint", "Belum ada pemakaian 7 hari terakhir."));
}

/* ---------------------------------------------------------------- galeri */
function renderGaleri(panel, data) {
  var items = asList(data, ["gallery", "items", "automations"]);
  clear(panel);
  panel.appendChild(el("h2", "section-title", "Galeri template publik"));
  panel.appendChild(el("p", "hint", "Salin template automation buatan user lain, jalankan pakai akunmu sendiri."));
  if (!items.length) { renderEmptyInto(panel, "Galeri masih kosong", "Belum ada template yang dipublikasikan."); return; }
  items.forEach(function (item) {
    var card = el("div", "card");
    card.appendChild(el("strong", null, item.name || "Tanpa nama"));
    var steps = Array.isArray(item.steps) ? item.steps.length : 0;
    var rating = item.rating_count ? (Number(item.rating_avg || 0).toFixed(1) + " dari " + fmtNumber(item.rating_count) + " penilaian") : "belum dinilai";
    card.appendChild(el("p", "hint", steps + " step · dipakai " + fmtNumber(item.uses || 0) + "× · " + rating));
    var row = el("div", "btn-row");
    var copyBtn = el("button", "btn btn-primary", "Salin template");
    copyBtn.type = "button";
    copyBtn.addEventListener("click", function () {
      copyBtn.disabled = true;
      api("/api/gallery/copy", { method: "POST", body: { automation_id: item.id } }).then(function () {
        copyBtn.textContent = "Tersalin ✓"; haptic("success");
        delete state.cache.automation;
      }, function (err) { copyBtn.disabled = false; showBanner(err.message); haptic("error"); });
    });
    row.appendChild(copyBtn);
    [1, 2, 3, 4, 5].forEach(function (stars) {
      var starBtn = el("button", "btn btn-star", String(stars) + "★");
      starBtn.type = "button";
      starBtn.setAttribute("aria-label", "Beri " + stars + " bintang");
      starBtn.addEventListener("click", function () {
        if (starBtn.disabled) return;
        starBtn.disabled = true;
        api("/api/gallery/rate", { method: "POST", body: { automation_id: item.id, stars: stars } })
          .then(function () { haptic("success"); loadTab("galeri", true); },
                function (err) { starBtn.disabled = false; showBanner(err.message); });
      });
      row.appendChild(starBtn);
    });
    card.appendChild(row);
    panel.appendChild(card);
  });
}
function renderEmptyInto(panel, title, text) {
  var box = el("div", "empty");
  box.appendChild(el("p", "empty-title", title));
  box.appendChild(el("p", "hint", text));
  panel.appendChild(box);
}

/* ---------------------------------------------------------------- donatur */
function fmtIdr(n) { return "Rp" + fmtNumber(n); }
function renderDonatur(panel, data) {
  var donors = asList(data, ["donors", "items"]);
  var goal = (data && data.goal) || {};
  clear(panel);
  panel.appendChild(el("h2", "section-title", "Donatur"));
  panel.appendChild(el("p", "hint", "Semua fitur gratis tanpa limit. Donasi QRIS sukarela untuk biaya server, lewat menu Donasi di bot."));
  var target = Number(goal.target_idr || 0), collected = Number(goal.collected_idr || 0);
  if (target > 0) {
    var pct = Math.min(100, Math.round(collected / target * 100));
    var card = el("div", "card");
    card.appendChild(el("strong", null, "Target bulan ini: " + fmtIdr(collected) + " / " + fmtIdr(target) + " (" + pct + "%)"));
    var track = el("div", "goal-track");
    var fill = el("div", "goal-fill");
    fill.style.width = pct + "%";
    track.appendChild(fill);
    card.appendChild(track);
    panel.appendChild(card);
  }
  if (!donors.length) { renderEmptyInto(panel, "Belum ada donatur publik", "Donatur yang memilih tampil akan muncul di sini."); }
  donors.forEach(function (d, i) {
    var card = el("div", "card donor-row");
    card.appendChild(el("span", "donor-rank", "#" + (i + 1)));
    card.appendChild(el("strong", null, d.name || "Anonim"));
    card.appendChild(el("span", "donor-total", fmtIdr(d.total_idr || 0)));
    panel.appendChild(card);
  });
  var isPublic = state.donorPublic === true;
  var toggle = el("button", "btn",
    isPublic ? "Sembunyikan saya dari daftar donatur" : "Tampilkan saya di daftar donatur");
  toggle.type = "button";
  toggle.addEventListener("click", function () {
    var next = state.donorPublic !== true;
    toggle.disabled = true;
    api("/api/donors/visibility", { method: "POST", body: { public: next } })
      .then(function () {
        state.donorPublic = next;
        toggle.textContent = next ? "Kamu tampil di daftar ✓" : "Kamu disembunyikan dari daftar ✓";
        haptic("success"); loadTab("donatur", true);
      }, function (err) { toggle.disabled = false; showBanner(err.message); });
  });
  panel.appendChild(toggle);
}

/* ---------------------------------------------------------------- akun */
function renderAkun(panel, data) {
  var accounts = asList(data, ["accounts", "items", "data"]);
  if (!accounts.length) {
    renderEmpty(panel, "Belum ada akun",
      "Tambahkan akun Telegram kamu lewat menu Akun Saya di bot, lalu kembali ke sini.");
    return;
  }
  clear(panel);
  panel.appendChild(el("h2", "section-title", "Akun saya (" + accounts.length + ")"));
  var list = el("div", "card-list");
  accounts.forEach(function (acc) {
    var card = el("div", "list-card");
    var top = el("div", "list-card-top");
    var name = pick(acc, ["name", "first_name"], "Akun Telegram");
    top.appendChild(el("div", "list-card-title", name));
    top.appendChild(statusBadge(acc.status));
    card.appendChild(top);
    var meta = [];
    if (acc.username) meta.push("@" + String(acc.username).replace(/^@/, ""));
    if (acc.phone_masked) meta.push(acc.phone_masked);
    if (acc.created_at) meta.push("sejak " + fmtDate(acc.created_at));
    card.appendChild(el("div", "list-card-meta", meta.join(" · ")));
    list.appendChild(card);
  });
  panel.appendChild(list);
  panel.appendChild(el("p", "hint",
    "⚠️ Nomor ditampilkan penuh. Session disimpan PLAINTEXT tanpa enkripsi — siapa pun yang mengakses database/file backup bisa memakai akunmu."));
}

/* ---------------------------------------------------------- automation */
function stepSummary(step) {
  if (!step || typeof step !== "object") return String(step || "");
  var type = pick(step, ["type", "kind"], "step");
  if (type === "send_message") return "Kirim: " + String(pick(step, ["text", "message"], "")).slice(0, 60);
  if (type === "delay") return "Tunggu " + pick(step, ["seconds", "delay"], 0) + " detik";
  if (type === "click_button") return "Klik tombol";
  if (type === "send_txt_line" || type === "send_txt_random") return "Kirim baris TXT";
  return String(type);
}
function renderAutomation(panel, data) {
  var items = asList(data, ["automations", "items", "data"]);
  if (!items.length) {
    renderEmpty(panel, "Belum ada automation",
      "Buat automation lewat menu Automation di bot, atau gabung workspace tim untuk memakai template bersama.");
    return;
  }
  clear(panel);
  panel.appendChild(el("h2", "section-title", "Automation saya (" + items.length + ")"));
  var list = el("div", "card-list");
  items.forEach(function (item) {
    var card = el("div", "list-card");
    var top = el("div", "list-card-top");
    top.appendChild(el("div", "list-card-title", pick(item, ["name", "title"], "Automation")));
    if (item.workspace_id || item.shared) top.appendChild(badge("Bersama", "accent"));
    var steps = Array.isArray(item.steps) ? item.steps : [];
    top.appendChild(badge(steps.length + " step", null));
    card.appendChild(top);
    if (steps.length) {
      card.appendChild(el("div", "list-card-meta",
        steps.slice(0, 3).map(stepSummary).join(" → ") + (steps.length > 3 ? " → …" : "")));
    }
    if (item.created_at) {
      card.appendChild(el("div", "list-card-meta", "Dibuat " + fmtDate(item.created_at)));
    }
    list.appendChild(card);
  });
  panel.appendChild(list);
  panel.appendChild(el("p", "hint", "Menjalankan automation dilakukan dari bot, memakai akun milikmu sendiri, tanpa limit."));
}

/* ----------------------------------------------------------- aktivitas */
var JOB_LABELS = {
  send: "Kirim pesan", join: "Gabung grup", send_txt: "Kirim file TXT",
  automation: "Automation", schedule: "Jadwal",
};
function renderAktivitas(panel, data) {
  var jobs = asList(data, ["jobs", "items", "data"]);
  if (!jobs.length) {
    renderEmpty(panel, "Belum ada aktivitas",
      "Proses kirim, gabung grup, dan automation yang kamu jalankan akan tercatat di sini.");
    return;
  }
  clear(panel);
  panel.appendChild(el("h2", "section-title", "Aktivitas terakhir"));
  var list = el("div", "card-list");
  jobs.forEach(function (job) {
    var card = el("div", "list-card");
    var top = el("div", "list-card-top");
    var kind = String(pick(job, ["kind", "type"], "proses"));
    top.appendChild(el("div", "list-card-title", JOB_LABELS[kind] || kind));
    top.appendChild(statusBadge(job.status));
    card.appendChild(top);
    var meta = [];
    var when = pick(job, ["finished_at", "created_at", "started_at"], "");
    if (when) meta.push(fmtDate(when));
    if (job.result) meta.push(String(job.result).slice(0, 160));
    card.appendChild(el("div", "list-card-meta", meta.join(" · ")));
    list.appendChild(card);
  });
  panel.appendChild(list);
}

/* ----------------------------------------------------------------- tim */
function copyText(text, btn) {
  var done = function () {
    var old = btn.textContent;
    btn.textContent = "Tersalin";
    haptic("ok");
    setTimeout(function () { btn.textContent = old; }, 1500);
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done, function () { fallbackCopy(text); done(); });
  } else {
    fallbackCopy(text);
    done();
  }
}
function fallbackCopy(text) {
  var ta = document.createElement("textarea");
  ta.value = text;
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.select();
  try { document.execCommand("copy"); } catch (e) { /* abaikan */ }
  document.body.removeChild(ta);
}

function workspaceCard(ws) {
  var card = el("div", "list-card");
  var top = el("div", "list-card-top");
  top.appendChild(el("div", "list-card-title", pick(ws, ["name", "title"], "Workspace")));
  var role = pick(ws, ["role", "my_role"], "");
  if (role) {
    var label = role === "owner" ? "Pemilik" : role === "admin" ? "Admin" : "Anggota";
    top.appendChild(badge(label, role === "owner" ? "accent" : null));
  }
  card.appendChild(top);
  var members = pick(ws, ["member_count", "members"], null);
  if (members !== null) {
    card.appendChild(el("div", "list-card-meta", fmtNumber(members) + " anggota"));
  }
  if (ws.invite_code) {
    var row = el("div", "invite-row");
    row.appendChild(el("div", "invite-code", ws.invite_code));
    var btn = el("button", "copy-btn", "Salin kode");
    btn.type = "button";
    btn.addEventListener("click", function () { copyText(String(ws.invite_code), btn); });
    row.appendChild(btn);
    card.appendChild(row);
  }
  return card;
}

function teamForm(title, desc, placeholder, buttonText, onSubmit) {
  var card = el("div", "form-card");
  card.appendChild(el("h3", null, title));
  card.appendChild(el("p", null, desc));
  var row = el("div", "form-row");
  var input = el("input", "text-input");
  input.type = "text";
  input.placeholder = placeholder;
  input.autocomplete = "off";
  var btn = el("button", "primary-btn", buttonText);
  btn.type = "button";
  var msg = el("p", "form-msg");
  msg.hidden = true;
  var submitting = false;
  function submit() {
    if (submitting) return;
    var value = input.value.trim();
    if (!value) {
      msg.textContent = "Isi dulu ya.";
      msg.className = "form-msg is-error";
      msg.hidden = false;
      return;
    }
    submitting = true;
    btn.disabled = true;
    btn.textContent = "Memproses…";
    msg.hidden = true;
    onSubmit(value).then(function (okText) {
      input.value = "";
      msg.textContent = okText;
      msg.className = "form-msg is-ok";
      msg.hidden = false;
      haptic("ok");
    }, function (err) {
      msg.textContent = err.message;
      msg.className = "form-msg is-error";
      msg.hidden = false;
      haptic("error");
    }).then(function () {
      submitting = false;
      btn.disabled = false;
      btn.textContent = buttonText;
    });
  }
  btn.addEventListener("click", submit);
  input.addEventListener("keydown", function (ev) {
    if (ev.key === "Enter") submit();
  });
  row.appendChild(input);
  row.appendChild(btn);
  card.appendChild(row);
  card.appendChild(msg);
  return card;
}

function renderTim(panel, data) {
  var workspaces = asList(data, ["workspaces", "items", "data"]);
  clear(panel);
  panel.appendChild(el("h2", "section-title", "Workspace tim saya"));
  if (!workspaces.length) {
    panel.appendChild(el("p", "hint",
      "Kamu belum tergabung di workspace mana pun. Buat workspace baru atau gabung memakai kode undangan dari teman tim."));
  } else {
    var list = el("div", "card-list");
    workspaces.forEach(function (ws) { list.appendChild(workspaceCard(ws)); });
    panel.appendChild(list);
  }

  panel.appendChild(teamForm(
    "Buat workspace",
    "Tanpa limit jumlah workspace. Kamu otomatis jadi pemilik dan dapat kode undangan.",
    "Nama workspace", "Buat",
    function (name) {
      return api("/api/workspaces", { method: "POST", body: { name: name } })
        .then(function () {
          return loadTab("tim", true).then(function () { return "Workspace dibuat."; });
        });
    }));

  panel.appendChild(teamForm(
    "Gabung workspace",
    "Masukkan kode undangan 10 karakter dari pemilik/admin workspace.",
    "Kode undangan", "Gabung",
    function (code) {
      return api("/api/workspaces/join", { method: "POST", body: { invite_code: code } })
        .then(function () {
          return loadTab("tim", true).then(function () { return "Berhasil gabung workspace."; });
        });
    }));

  panel.appendChild(el("p", "hint",
    "Workspace hanya berbagi template automation. Akun Telegram tidak pernah dibagi — menjalankan template bersama tetap memakai akun milikmu sendiri, tanpa limit."));
}

/* ------------------------------------------------------------- routing */
var TABS = {
  dashboard: { path: "/api/dashboard", render: renderDashboard },
  akun: { path: "/api/accounts", render: renderAkun },
  automation: { path: "/api/automations", render: renderAutomation },
  aktivitas: { path: "/api/jobs", render: renderAktivitas },
  tim: { path: "/api/workspaces", render: renderTim },
  galeri: { path: "/api/gallery", render: renderGaleri },
  donatur: { path: "/api/donors", render: renderDonatur },
};

function panelFor(tab) {
  return document.getElementById("panel-" + tab);
}

function loadTab(tab, force) {
  var def = TABS[tab];
  var panel = panelFor(tab);
  if (!def || !panel) return Promise.resolve();
  if (!force && state.cache[tab]) {
    def.render(panel, state.cache[tab]);
    return Promise.resolve();
  }
  if (state.loading[tab]) {
    // Refresh paksa saat muatan berjalan: ulangi setelah selesai agar
    // data basi tidak tertinggal (dulu diam-diam diabaikan).
    if (force && state.loadingPromise[tab]) {
      return state.loadingPromise[tab].then(function () {
        return loadTab(tab, true);
      });
    }
    return Promise.resolve();
  }
  state.loading[tab] = true;
  if (!state.cache[tab]) renderLoading(panel);
  setRefreshing(true);
  var promise = api(def.path).then(function (data) {
    state.cache[tab] = data;
    if (state.tab === tab) def.render(panel, data);
    hideBanner();
  }, function (err) {
    if (state.cache[tab]) {
      def.render(panel, state.cache[tab]);
    } else {
      renderEmpty(panel, "Gagal memuat", err.message);
    }
    showBanner(err.message);
  }).then(function () {
    state.loading[tab] = false;
    delete state.loadingPromise[tab];
    setRefreshing(false);
  });
  state.loadingPromise[tab] = promise;
  return promise;
}

function switchTab(tab) {
  if (!TABS[tab]) return;
  state.tab = tab;
  var buttons = document.querySelectorAll(".tab-btn");
  buttons.forEach(function (btn) {
    btn.classList.toggle("is-active", btn.getAttribute("data-tab") === tab);
  });
  Object.keys(TABS).forEach(function (key) {
    panelFor(key).hidden = key !== tab;
  });
  window.scrollTo(0, 0);
  loadTab(tab, false);
}

document.querySelectorAll(".tab-btn").forEach(function (btn) {
  btn.addEventListener("click", function () {
    haptic("select");
    switchTab(btn.getAttribute("data-tab"));
  });
});

var refreshBtn = document.getElementById("refresh-btn");
function setRefreshing(on) {
  refreshBtn.classList.toggle("is-spinning", !!on);
}
refreshBtn.addEventListener("click", function () {
  hideBanner();
  loadMe(true);
  loadTab(state.tab, true);
});

/* ------------------------------------------------------------------ me */
function loadMe(force) {
  if (state.meLoaded && !force) return Promise.resolve();
  return api("/api/me").then(function (data) {
    state.meLoaded = true;
    var me = (data && (data.user || data.profile || data.me)) || data || {};
    var name = pick(me, ["first_name", "name", "username"], "");
    if (name) document.getElementById("greeting").textContent = "Halo, " + name + "!";
    if (typeof me.donor_public === "boolean") state.donorPublic = me.donor_public;
    if (me.is_supporter || me.supporter) {
      document.getElementById("supporter-badge").hidden = false;
    }
    var sub = [];
    if (me.username) sub.push("@" + String(me.username).replace(/^@/, ""));
    sub.push("semua fitur gratis");
    document.getElementById("subtitle").textContent = "TeleKu Pro · " + sub.join(" · ");
  }, function () {
    /* sapaan dari initDataUnsafe sebagai cadangan tampilan saja */
    var user = tg && tg.initDataUnsafe && tg.initDataUnsafe.user;
    if (user && user.first_name) {
      document.getElementById("greeting").textContent = "Halo, " + user.first_name + "!";
    }
  });
}

/* ---------------------------------------------------------------- init */
function applyTheme() {
  if (!tg) return;
  var params = tg.themeParams || {};
  var map = {
    bg_color: "--tg-theme-bg-color",
    text_color: "--tg-theme-text-color",
    hint_color: "--tg-theme-hint-color",
    link_color: "--tg-theme-link-color",
    button_color: "--tg-theme-button-color",
    button_text_color: "--tg-theme-button-text-color",
    secondary_bg_color: "--tg-theme-secondary-bg-color",
    section_bg_color: "--tg-theme-section-bg-color",
  };
  Object.keys(map).forEach(function (key) {
    var value = params[key];
    if (typeof value === "string" &&
        (/^#[0-9a-fA-F]{3,8}$/.test(value) ||
         /^rgba?\(\s*[0-9.,\s%]+\)$/.test(value))) {
      document.documentElement.style.setProperty(map[key], value);
    }
  });
  if (tg.colorScheme) document.documentElement.style.colorScheme = tg.colorScheme;
}

if (tg) {
  applyTheme();
  if (tg.onEvent) tg.onEvent("themeChanged", applyTheme);
  tg.ready();
  if (tg.expand) tg.expand();
} else {
  showBanner("Halaman ini dirancang dibuka dari dalam bot Telegram. Data mungkin tidak termuat di browser biasa.");
}

loadMe(false);
switchTab("dashboard");
