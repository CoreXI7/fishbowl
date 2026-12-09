(function () {
  "use strict";

  var SVGNS = "http://www.w3.org/2000/svg";
  var SLOTS = 300;
  var POLL_URL = "/api/monitor";
  var POLL_MS = 1000;
  var hist = Object.create(null);
  var maxMhz = Object.create(null);   /* highest clock seen, per machine */
  var P = "";                          /* id + history prefix: "" = this server, "p-" = the second machine */
  var peerShown = false;
  var peerTpl = [];                    /* pristine copies of the CPU and GPU sections, cloned before the first render */
  var failures = 0;
  var timer = null;
  var inFlight = false;

  function $(id) {
    return document.getElementById(P + id);
  }

  function num(v) {
    return (typeof v === "number" && isFinite(v)) ? v : null;
  }

  function fmt(v, digits) {
    var n = num(v);
    if (n === null) return "\u2013";
    if (digits === undefined) digits = 0;
    return n.toFixed(digits);
  }

  function gb(bytes) {
    var n = num(bytes);
    return n === null ? null : n / 1e9;
  }

  function ghz(mhz) {
    var n = num(mhz);
    return n === null ? "\u2013" : (n / 1000).toFixed(2);
  }

  function pct1(v) {
    var n = num(v);
    return n === null ? "\u2013" : n.toFixed(1) + "%";
  }

  function histPush(key, v) {
    var n = num(v);
    if (n === null) return;
    var a = hist[P + key];
    if (!a) {
      a = [];
      hist[P + key] = a;
    }
    a.push(n);
    if (a.length > SLOTS) a.splice(0, a.length - SLOTS);
  }

  function histMax(key) {
    var a = hist[P + key];
    if (!a || !a.length) return null;
    var m = -Infinity;
    for (var i = 0; i < a.length; i++) {
      if (a[i] > m) m = a[i];
    }
    return m === -Infinity ? null : m;
  }

  function svgEl(tag, attrs) {
    var el = document.createElementNS(SVGNS, tag);
    if (attrs) {
      for (var k in attrs) {
        if (Object.prototype.hasOwnProperty.call(attrs, k)) {
          el.setAttribute(k, attrs[k]);
        }
      }
    }
    return el;
  }

  function setText(id, text) {
    var el = $(id);
    if (el) el.textContent = (text === null || text === undefined) ? "" : String(text);
  }

  function setWidth(el, v) {
    if (!el) return;
    var n = num(v);
    el.style.width = (n === null ? 0 : Math.max(0, Math.min(100, n))) + "%";
  }

  /* ---------------------------------------------------------------- */
  /* Chart                                                             */
  /* ---------------------------------------------------------------- */

  function chart(el, key, colorVar) {
    if (!el) return;
    var color = (el.dataset && el.dataset.color) ? el.dataset.color : colorVar;
    if (color) el.style.color = "var(--" + color + ")";

    var c = el.__monChart;
    if (!c) {
      var svg = svgEl("svg", { viewBox: "0 0 600 120", preserveAspectRatio: "none" });
      svg.setAttribute("class", "mon-chart-svg");

      var ys = [25, 50, 75];
      for (var gi = 0; gi < ys.length; gi++) {
        var gy = 120 - (ys[gi] / 100) * 120;
        var grid = svgEl("line", { x1: "0", y1: String(gy), x2: "600", y2: String(gy) });
        grid.setAttribute("class", "mon-grid");
        svg.appendChild(grid);
      }

      var area = svgEl("path", {});
      area.setAttribute("class", "mon-area");

      var plot = svgEl("polyline", { "vector-effect": "non-scaling-stroke" });
      plot.setAttribute("class", "mon-line");

      var cursor = svgEl("line", { x1: "0", y1: "0", x2: "0", y2: "120" });
      cursor.setAttribute("class", "mon-cursor");
      cursor.style.display = "none";

      svg.appendChild(area);
      svg.appendChild(plot);
      svg.appendChild(cursor);

      var axis = document.createElement("div");
      axis.className = "mon-axis-row";
      axis.style.display = "flex";
      axis.style.justifyContent = "space-between";
      var a1 = document.createElement("span");
      a1.className = "mon-axis";
      a1.textContent = "5 min ago";
      var a2 = document.createElement("span");
      a2.className = "mon-axis";
      a2.textContent = "now";
      axis.appendChild(a1);
      axis.appendChild(a2);

      var tip = document.createElement("div");
      tip.className = "mon-tip";
      tip.style.display = "none";

      el.appendChild(svg);
      el.appendChild(axis);
      el.appendChild(tip);

      c = { svg: svg, area: area, plot: plot, cursor: cursor, tip: tip, key: key };
      el.__monChart = c;

      svg.addEventListener("mousemove", function (ev) {
        chartMove(el, ev);
      });
      svg.addEventListener("mouseleave", function () {
        c.cursor.style.display = "none";
        c.tip.style.display = "none";
      });
    }

    c.key = P + key;

    var arr = hist[c.key] || [];
    var n = arr.length;
    var start = SLOTS - n;
    var pts = [];
    var dParts = [];
    var firstX = 0;
    var lastX = 0;

    for (var i = 0; i < n; i++) {
      var v = num(arr[i]);
      if (v === null) continue;
      if (v < 0) v = 0;
      else if (v > 100) v = 100;
      var slot = start + i;
      var x = slot / (SLOTS - 1) * 600;
      var y = 120 - (v / 100) * 120;
      pts.push(x.toFixed(1) + "," + y.toFixed(1));
      dParts.push((dParts.length ? "L" : "M") + x.toFixed(1) + " " + y.toFixed(1));
      if (dParts.length === 1) firstX = x;
      lastX = x;
    }

    c.plot.setAttribute("points", pts.join(" "));

    if (dParts.length) {
      dParts.push("L" + lastX.toFixed(1) + " 120");
      dParts.push("L" + firstX.toFixed(1) + " 120");
      dParts.push("Z");
      c.area.setAttribute("d", dParts.join(" "));
    } else {
      c.area.setAttribute("d", "");
    }
  }

  function chartMove(el, ev) {
    var c = el.__monChart;
    if (!c) return;
    var rect = c.svg.getBoundingClientRect();
    if (!rect.width) return;

    var f = (ev.clientX - rect.left) / rect.width;
    if (f < 0) f = 0;
    else if (f > 1) f = 1;

    var slot = Math.round(f * (SLOTS - 1));
    var x = slot / (SLOTS - 1) * 600;
    c.cursor.setAttribute("x1", String(x));
    c.cursor.setAttribute("x2", String(x));
    c.cursor.style.display = "";

    var arr = hist[c.key] || [];
    var start = SLOTS - arr.length;
    var idx = slot - start;
    if (idx < 0 || idx >= arr.length) {
      c.tip.style.display = "none";
      return;
    }

    var v = num(arr[idx]);
    if (v === null) {
      c.tip.style.display = "none";
      return;
    }

    c.tip.textContent = Math.round(v) + "% \u00b7 " + (SLOTS - 1 - slot) + " s ago";
    c.tip.style.left = (f * 100) + "%";
    c.tip.style.top = "6px";
    c.tip.style.transform = "translateX(-50%)";
    c.tip.style.display = "";
  }

  /* ---------------------------------------------------------------- */
  /* Sparkline                                                         */
  /* ---------------------------------------------------------------- */

  function spark(key, minRange) {
    var svg = svgEl("svg", { viewBox: "0 0 200 32", preserveAspectRatio: "none" });
    svg.setAttribute("class", "mon-spark");
    var poly = svgEl("polyline", {});
    svg.appendChild(poly);
    svg.__monPoly = poly;
    updateSpark(svg, key, minRange);
    return svg;
  }

  function updateSpark(svg, key, minRange) {
    if (!svg) return;
    var poly = svg.__monPoly;
    if (!poly) return;

    var src = hist[P + key] || [];
    var values = src.slice(-60);
    var pts = [];

    if (values.length) {
      var min = null;
      var max = null;
      var i;
      for (i = 0; i < values.length; i++) {
        var v = num(values[i]);
        if (v === null) continue;
        if (min === null || v < min) min = v;
        if (max === null || v > max) max = v;
      }

      if (min !== null && max !== null) {
        var range = max - min;
        var mr = num(minRange);
        if (mr === null) mr = 0;
        if (range < mr) {
          var middle = (min + max) / 2;
          min = middle - mr / 2;
          max = middle + mr / 2;
          range = mr;
        }

        for (i = 0; i < values.length; i++) {
          var val = num(values[i]);
          if (val === null) continue;
          var x = values.length > 1 ? (i / (values.length - 1)) * 200 : 200;
          var y = range === 0 ? 16 : 32 - ((val - min) / range) * 32;
          pts.push(x.toFixed(1) + "," + y.toFixed(1));
        }
      }
    }

    poly.setAttribute("points", pts.join(" "));
  }

  /* ---------------------------------------------------------------- */
  /* Tile                                                              */
  /* ---------------------------------------------------------------- */

  function tile(id, o) {
    o = o || {};
    var el = $(id);
    if (!el) return;

    var r = el.__monTile;
    if (!r) {
      var th = document.createElement("div");
      th.className = "mon-th";
      var label = document.createElement("span");
      label.className = "mon-tile-label";
      var status = document.createElement("span");
      th.appendChild(label);
      th.appendChild(status);

      var val = document.createElement("div");
      val.className = "mon-val";
      var value = document.createElement("span");
      var unit = document.createElement("small");
      val.appendChild(value);
      val.appendChild(unit);

      var meter = document.createElement("div");
      meter.className = "meter";
      var bar = document.createElement("i");
      meter.appendChild(bar);

      var trend = document.createElement("div");
      trend.className = "mon-trend";
      var sparkSvg = spark(o.trendKey, o.trendMin);
      trend.appendChild(sparkSvg);

      var sub = document.createElement("div");
      sub.className = "mon-sub";

      el.appendChild(th);
      el.appendChild(val);
      el.appendChild(meter);
      el.appendChild(trend);
      el.appendChild(sub);

      r = {
        label: label,
        status: status,
        value: value,
        unit: unit,
        bar: bar,
        sparkSvg: sparkSvg,
        sub: sub
      };
      el.__monTile = r;
    }

    r.label.textContent = o.label === null || o.label === undefined ? "" : String(o.label);

    if (o.status && o.status.word) {
      r.status.textContent = "\u25cf " + o.status.word;
      r.status.className = o.status.level === "crit" ? "crit-t" : "warn-t";
    } else {
      r.status.textContent = "";
      r.status.className = "";
    }

    if (o.value === null || o.value === undefined) {
      r.value.textContent = "\u2013";
    } else {
      r.value.textContent = String(o.value);
    }

    r.unit.textContent = o.unit === null || o.unit === undefined ? "" : String(o.unit);

    var b = num(o.bar);
    r.bar.style.width = (b === null ? 0 : Math.max(0, Math.min(100, b))) + "%";
    if (o.barWarn) r.bar.classList.add("warn");
    else r.bar.classList.remove("warn");

    updateSpark(r.sparkSvg, o.trendKey, o.trendMin);

    r.sub.textContent = o.sub === null || o.sub === undefined ? "" : String(o.sub);
  }

  /* ---------------------------------------------------------------- */
  /* CPU                                                               */
  /* ---------------------------------------------------------------- */

  function renderCpu(cpu) {
    cpu = cpu || {};

    setText("cpu-model", cpu.model === null || cpu.model === undefined ? "\u2013" : cpu.model);

    var pct = num(cpu.pct);
    setText("cpu-pct", pct === null ? "\u2013" : String(Math.round(pct)));
    histPush("cpu", pct);
    chart($("cpu-chart"), "cpu", "acc");

    var split = $("cpu-split");
    if (split) {
      setWidth(split.querySelector(".s-user"), cpu.user);
      setWidth(split.querySelector(".s-sys"), cpu.system);
      setWidth(split.querySelector(".s-io"), cpu.iowait);
    }
    setText("cpu-user", pct1(cpu.user));
    setText("cpu-sys", pct1(cpu.system));
    setText("cpu-io", pct1(cpu.iowait));

    var power = num(cpu.power_w);
    histPush("cpu-w", power);
    var limit = num(cpu.power_limit_w);
    var peak = histMax("cpu-w");
    var denom;
    var powerSub;
    if (limit !== null) {
      denom = limit;
      powerSub = "limit " + fmt(limit, 0) + " W";
    } else {
      denom = Math.max((peak === null ? 0 : peak) * 1.15, 120);
      powerSub = peak === null ? "not readable on this machine" : "peak " + fmt(peak, 0) + " W";
    }
    tile("t-cpu-power", {
      label: "Package power",
      value: fmt(power, 1),
      unit: "W",
      bar: power !== null && denom > 0 ? (power / denom) * 100 : null,
      trendKey: "cpu-w",
      sub: powerSub
    });

    var temps = Array.isArray(cpu.temps) ? cpu.temps : [];
    var hot = null;
    var hotObj = null;
    for (var ti = 0; ti < temps.length; ti++) {
      var t = temps[ti];
      if (!t) continue;
      var tc = num(t.c);
      if (tc === null) continue;
      if (!hot || tc > hot.c) {
        hot = { c: tc, warn: num(t.warn), crit: num(t.crit) };
        hotObj = t;
      }
    }

    var tempBar = null;
    var tempStatus = null;
    if (hot) {
      if (hot.crit !== null) tempBar = (hot.c / (hot.crit + 10)) * 100;
      if (hot.crit !== null && hot.c >= hot.crit) tempStatus = { word: "hot", level: "crit" };
      else if (hot.warn !== null && hot.c >= hot.warn) tempStatus = { word: "warm", level: "warn" };
    }

    var ccdParts = [];
    for (var tj = 0; tj < temps.length; tj++) {
      var tt = temps[tj];
      if (!tt || tt === hotObj) continue;
      var lab = String(tt.label === null || tt.label === undefined ? "" : tt.label);
      if (lab.indexOf("CPU CCD") !== 0) continue;
      var cc = num(tt.c);
      if (cc === null) continue;
      ccdParts.push(lab.replace(/^CPU\s+/, "") + " " + Math.round(cc) + "\u00b0");
    }
    tile("t-cpu-temp", {
      label: "Temperature",
      value: hot ? fmt(hot.c, 1) : "\u2013",
      unit: "\u00b0C",
      bar: tempBar,
      status: tempStatus,
      sub: ccdParts.length ? ccdParts.join(" \u00b7 ") : "\u2013"
    });

    var threads = Array.isArray(cpu.threads) ? cpu.threads : [];
    var sum = 0;
    var count = 0;
    var curMax = null;
    for (var ci = 0; ci < threads.length; ci++) {
      var mhz = num(threads[ci] && threads[ci].mhz);
      if (mhz === null) continue;
      sum += mhz;
      count++;
      if (curMax === null || mhz > curMax) curMax = mhz;
    }
    if (curMax !== null) maxMhz[P] = maxMhz[P] === undefined ? curMax : Math.max(maxMhz[P], curMax);
    var maxCpuMhz = maxMhz[P] === undefined ? null : maxMhz[P];
    var avgMhz = count ? sum / count : null;
    tile("t-cpu-clock", {
      label: "Clock",
      value: ghz(avgMhz),
      unit: "GHz",
      bar: avgMhz !== null && maxCpuMhz ? (avgMhz / maxCpuMhz) * 100 : null,
      sub: "max " + ghz(maxCpuMhz) + " GHz"
    });

    var load = Array.isArray(cpu.load) ? cpu.load : [];
    var l0 = num(load[0]);
    var l1 = num(load[1]);
    var l2 = num(load[2]);
    var nthreads = num(cpu.nthreads);
    tile("t-cpu-load", {
      label: "Load average",
      value: fmt(l0, 2),
      unit: "1 min",
      bar: l0 !== null && nthreads ? (l0 / nthreads) * 100 : null,
      sub: "5 min " + fmt(l1, 2) + " \u00b7 15 min " + fmt(l2, 2) + " \u00b7 " +
        fmt(nthreads, 0) + " threads"
    });

    var psi = num(cpu.psi_some10);
    var psiStatus = null;
    if (psi !== null && psi > 25) psiStatus = { word: "high", level: "crit" };
    else if (psi !== null && psi > 10) psiStatus = { word: "warm", level: "warn" };
    tile("t-cpu-psi", {
      label: "CPU pressure",
      value: fmt(psi, 1),
      unit: "%",
      bar: psi === null ? null : psi * 2,
      status: psiStatus,
      sub: "time something waited for a CPU"
    });

    var memTotal = num(cpu.mem_total);
    var memAvail = num(cpu.mem_avail);
    var memUsed = memTotal !== null && memAvail !== null ? memTotal - memAvail : null;
    tile("t-cpu-mem", {
      label: "Memory",
      value: fmt(gb(memUsed), 1),
      unit: "GB",
      bar: memUsed !== null && memTotal ? (memUsed / memTotal) * 100 : null,
      sub: "of " + fmt(gb(memTotal), 1) + " GB \u00b7 " +
        fmt(gb(memAvail), 1) + " GB free"
    });

    renderThreads(cpu);
  }

  function renderThreads(cpu) {
    var threads = Array.isArray(cpu.threads) ? cpu.threads : [];
    setText("cpu-threads-n", threads.length + " threads");

    var container = $("cpu-ccds");
    if (!container) return;

    var groups = Object.create(null);
    var order = [];
    var i;

    for (i = 0; i < threads.length; i++) {
      var t = threads[i] || {};
      var g = (t.group === null || t.group === undefined) ? "0" : String(t.group);
      if (!groups[g]) {
        groups[g] = { items: [] };
        order.push(g);
      }
      groups[g].items.push({ t: t, idx: i });
    }

    order.sort(function (a, b) {
      var na = Number(a);
      var nb = Number(b);
      if (isFinite(na) && isFinite(nb)) return na - nb;
      return a < b ? -1 : a > b ? 1 : 0;
    });

    var sig = threads.length + "|" + order.join(",");
    if (container.__monSig !== sig) {
      container.textContent = "";
      var ref = { groups: order.slice(), heads: [], cells: [] };
      for (var gi = 0; gi < order.length; gi++) {
        var group = groups[order[gi]];
        var ccd = document.createElement("div");
        ccd.className = "mon-ccd";
        var head = document.createElement("div");
        head.className = "mon-ccd-h";
        var gridEl = document.createElement("div");
        gridEl.className = "mon-cells";
        var cells = [];
        for (var ii = 0; ii < group.items.length; ii++) {
          var cell = document.createElement("span");
          cell.className = "mon-cell";
          gridEl.appendChild(cell);
          cells.push(cell);
        }
        ccd.appendChild(head);
        ccd.appendChild(gridEl);
        container.appendChild(ccd);
        ref.heads.push(head);
        ref.cells.push(cells);
      }
      container.__monSig = sig;
      container.__monRef = ref;
    }

    ref = container.__monRef;
    if (!ref) return;

    for (gi = 0; gi < ref.groups.length; gi++) {
      var gk = ref.groups[gi];
      var grp = groups[gk];
      if (!grp) continue;

      var sum = 0;
      var cnt = 0;
      var maxMhz = null;

      for (ii = 0; ii < grp.items.length; ii++) {
        var item = grp.items[ii];
        var th = item.t;
        var use = num(th.use);
        var mhz = num(th.mhz);

        if (use !== null) {
          sum += use;
          cnt++;
        }
        if (mhz !== null && (maxMhz === null || mhz > maxMhz)) maxMhz = mhz;

        var cellEl = ref.cells[gi] && ref.cells[gi][ii];
        if (cellEl) {
          var lvl = use === null ? 0 :
            use < 5 ? 0 : use < 25 ? 1 : use < 50 ? 2 : use < 75 ? 3 : 4;
          cellEl.setAttribute("data-l", String(lvl));
          cellEl.setAttribute("title", "thread " + (item.idx + 1) + " \u00b7 " +
            (use === null ? "\u2013" : Math.round(use) + "%") + " \u00b7 " +
            ghz(mhz) + " GHz");
        }
      }

      var avg = cnt ? sum / cnt : null;
      var numG = Number(gk);
      var ccdLabel = "CCD " + (isFinite(numG) ? numG + 1 : gk);
      ref.heads[gi].textContent = ccdLabel + " \u00b7 avg " +
        (avg === null ? "\u2013" : Math.round(avg) + "%") + " \u00b7 max " +
        ghz(maxMhz) + " GHz";
    }
  }

  /* ---------------------------------------------------------------- */
  /* Top CPU users                                                     */
  /* ---------------------------------------------------------------- */

  function renderTop(top) {
    if (P) setText("cpu-top-note", "refreshed every 2 s");
    var list = $("cpu-top");
    if (!list) return;

    while (list.children.length < 6) {
      var li = document.createElement("li");
      li.className = "mon-item";

      var name = document.createElement("span");
      name.className = "mon-item-name";
      var kind = document.createElement("span");
      kind.className = "mon-item-kind";
      var meter = document.createElement("div");
      meter.className = "meter";
      var bar = document.createElement("i");
      meter.appendChild(bar);
      var val = document.createElement("span");
      val.className = "mon-item-val";

      li.appendChild(name);
      li.appendChild(kind);
      li.appendChild(meter);
      li.appendChild(val);
      list.appendChild(li);
    }

    var items = Array.isArray(top) ? top.slice(0, 6) : [];
    var biggest = 0;
    var i;
    for (i = 0; i < items.length; i++) {
      var bv = num(items[i] && items[i].cpu);
      if (bv !== null && bv > biggest) biggest = bv;
    }

    for (i = 0; i < list.children.length; i++) {
      var item = list.children[i];
      var entry = items[i];

      if (!entry) {
        item.hidden = true;
        continue;
      }
      item.hidden = false;

      var c = num(entry.cpu);
      var nameEl = item.children[0];
      var kindEl = item.children[1];
      var meterEl = item.children[2];
      var barEl = meterEl.children[0];
      var valEl = item.children[3];

      nameEl.textContent = entry.name === null || entry.name === undefined ? "\u2013" : String(entry.name);
      kindEl.textContent = entry.kind === null || entry.kind === undefined ? "\u2013" : String(entry.kind);
      barEl.style.width = (c !== null && biggest > 0
        ? Math.max(0, Math.min(100, (c / biggest) * 100))
        : 0) + "%";
      valEl.textContent = c === null ? "\u2013" : c.toFixed(1) + "%";
    }
  }

  /* ---------------------------------------------------------------- */
  /* GPU                                                               */
  /* ---------------------------------------------------------------- */

  var THROTTLE_LABELS = {
    "idle": "Idle",
    "power-cap": "Power limit",
    "hw-slowdown": "Hardware slowdown",
    "sw-thermal": "Thermal (driver)",
    "hw-thermal": "Thermal (hardware)",
    "power-brake": "Power brake",
    "app-clocks": "App clock limit",
    "sync-boost": "Sync boost",
    "display-clocks": "Display clocks"
  };

  function renderThrottle(throttle) {
    var el = $("gpu-throttle");
    if (!el) return;

    if (throttle === null || throttle === undefined) {
      el.textContent = "Needs the collector update for this";
      return;
    }

    el.textContent = "";
    var words = Array.isArray(throttle) ? throttle : [];

    if (!words.length) {
      var none = document.createElement("span");
      none.className = "mon-chip ok";
      none.textContent = "None";
      el.appendChild(none);
      return;
    }

    for (var i = 0; i < words.length; i++) {
      var word = String(words[i]);
      var chip = document.createElement("span");
      var calm = word === "idle" || word === "sync-boost";
      chip.className = "mon-chip " + (calm ? "calm" : "warn");
      chip.textContent = Object.prototype.hasOwnProperty.call(THROTTLE_LABELS, word)
        ? THROTTLE_LABELS[word]
        : word;
      el.appendChild(chip);
    }
  }

  function renderGpu(gpu) {
    var section = $("mon-gpu");
    var hero = section ? section.querySelector(".mon-hero") : null;
    var tiles = section ? section.querySelector(".mon-tiles") : null;
    var blocks = section ? section.querySelectorAll(".mon-block") : [];
    var none = $("gpu-none");
    var note = $("gpu-note");
    var i;

    if (gpu === null || gpu === undefined) {
      if (hero) hero.hidden = true;
      if (tiles) tiles.hidden = true;
      for (i = 0; i < blocks.length; i++) {
        blocks[i].hidden = blocks[i] !== none;
      }
      if (none) none.hidden = false;
      return;
    }

    if (hero) hero.hidden = false;
    if (tiles) tiles.hidden = false;
    for (i = 0; i < blocks.length; i++) {
      blocks[i].hidden = blocks[i] === none;
    }
    if (none) none.hidden = true;

    setText("gpu-model", gpu.name === null || gpu.name === undefined ? "\u2013" : gpu.name);

    var util = num(gpu.util);
    setText("gpu-pct", util === null ? "\u2013" : String(Math.round(util)));
    histPush("gpu", util);
    chart($("gpu-chart"), "gpu", "acc2");

    var enc = num(gpu.enc);
    var dec = num(gpu.dec);
    setText("gpu-enc", enc === null ? "\u2013" : Math.round(enc) + "%");
    setText("gpu-dec", dec === null ? "\u2013" : Math.round(dec) + "%");
    setWidth($("gpu-enc-bar"), enc);
    setWidth($("gpu-dec-bar"), dec);

    var sessions = num(gpu.sessions);
    var sessionsText;
    if (sessions === null) sessionsText = "\u2013";
    else if (sessions <= 0) sessionsText = "No transcodes";
    else if (sessions === 1) sessionsText = "1 transcode";
    else sessionsText = sessions + " transcodes";
    setText("gpu-sessions", sessionsText);

    var memUsed = num(gpu.mem_used);
    var memTotal = num(gpu.mem_total);
    var usedGb = memUsed === null ? null : memUsed / 1024;
    var totalGb = memTotal === null ? null : memTotal / 1024;
    tile("t-gpu-vram", {
      label: "VRAM",
      value: fmt(usedGb, 1),
      unit: "GB",
      bar: memUsed !== null && memTotal ? (memUsed / memTotal) * 100 : null,
      sub: "of " + fmt(totalGb, 1) + " GB \u00b7 memory busy " +
        fmt(num(gpu.mem_util), 0) + "%"
    });

    var power = num(gpu.power);
    histPush("gpu-w", power);
    var powerLimit = num(gpu.power_limit);
    tile("t-gpu-power", {
      label: "Power",
      value: fmt(power, 1),
      unit: "W",
      bar: power !== null && powerLimit ? (power / powerLimit) * 100 : null,
      trendKey: "gpu-w",
      sub: "limit " + fmt(powerLimit, 0) + " W"
    });

    var temp = num(gpu.temp);
    histPush("gpu-t", temp);
    var tempStatus = null;
    if (temp !== null && temp >= 87) tempStatus = { word: "hot", level: "crit" };
    else if (temp !== null && temp >= 80) tempStatus = { word: "warm", level: "warn" };
    tile("t-gpu-temp", {
      label: "Temperature",
      value: fmt(temp, 0),
      unit: "\u00b0C",
      bar: temp === null ? null : temp,
      status: tempStatus,
      trendKey: "gpu-t",
      sub: ""
    });

    var clk = num(gpu.clk_gr);
    var clkMax = num(gpu.clk_gr_max);
    var clkMem = num(gpu.clk_mem);
    tile("t-gpu-clock", {
      label: "Graphics clock",
      value: fmt(clk, 0),
      unit: "MHz",
      bar: clk !== null && clkMax ? (clk / clkMax) * 100 : null,
      sub: "max " + fmt(clkMax, 0) + " MHz \u00b7 memory " + fmt(clkMem, 0) + " MHz"
    });

    var pstate = num(gpu.pstate);
    tile("t-gpu-pstate", {
      label: "Performance state",
      value: pstate === null ? "\u2013" : "P" + Math.round(pstate),
      bar: pstate === null ? null : ((12 - pstate) / 12) * 100,
      sub: "P0 = full speed \u00b7 P8+ = idle"
    });

    var fan = num(gpu.fan);
    tile("t-gpu-fan", {
      label: "Fan",
      value: fmt(fan, 0),
      unit: "%",
      bar: fan,
      sub: ""
    });

    renderThrottle(gpu.throttle);

    if (note) {
      note.hidden = gpu.fast !== false;
      if (gpu.fast === false) {
        note.textContent = "GPU numbers refresh every ~10 s until the collector is updated.";
      }
    }
  }

  /* ---------------------------------------------------------------- */
  /* Render / poll                                                     */
  /* ---------------------------------------------------------------- */

  function renderMachine(m) {
    try {
      renderCpu(m.cpu);
    } catch (e) {
      /* one bad CPU field must not stop the page */
    }
    try {
      renderGpu(m.gpu);
    } catch (e) {
      /* one bad GPU field must not stop the page */
    }
    try {
      renderTop(m.top);
    } catch (e) {
      /* ignore */
    }
  }

  /* Copy the CPU and GPU sections before anything is drawn into them, ids (and the ids they point at) prefixed "p-". */
  function keepPeerTemplates() {
    ["mon-cpu", "mon-gpu"].forEach(function (id) {
      var src = document.getElementById(id);
      if (!src) return;
      var copy = src.cloneNode(true);
      [copy].concat(Array.prototype.slice.call(copy.querySelectorAll("[id],[aria-labelledby]"))).forEach(function (el) {
        if (el.id) el.id = "p-" + el.id;
        var lb = el.getAttribute("aria-labelledby");
        if (lb) el.setAttribute("aria-labelledby", "p-" + lb);
      });
      peerTpl.push(copy);
    });
  }

  function hostTag(section, name) {
    if (!section) return;
    var head = section.querySelector(".mon-head");
    if (!head) return;
    var tag = head.querySelector(".mon-host");
    if (!tag) {
      tag = document.createElement("span");
      tag.className = "mon-host";
      head.insertBefore(tag, head.firstChild);
    }
    tag.textContent = name;
  }

  /* Second machine: CPUs side by side on top, GPUs below (the grid order comes from CSS). */
  function showPeer(d) {
    var main = document.getElementById("mon");
    if (!peerShown && main && peerTpl.length === 2) {
      main.appendChild(peerTpl[0]);
      main.appendChild(peerTpl[1]);
      main.classList.add("mon-two");
      peerShown = true;
    }
    if (!peerShown) return;
    var p = d.peer;
    var name = typeof p.name === "string" && p.name ? p.name : (peerTpl[0].querySelector(".mon-host") || {}).textContent || "";
    var local = typeof d.local_name === "string" && d.local_name ? d.local_name : "This server";
    hostTag(document.getElementById("mon-cpu"), local);
    hostTag(document.getElementById("mon-gpu"), local);
    hostTag(peerTpl[0], name);
    hostTag(peerTpl[1], name);
    peerTpl.forEach(function (s) { s.classList.toggle("mon-peer-off", !!p.offline); });
    if (p.offline) {
      peerTpl.forEach(function (s) {
        var model = s.querySelector(".mon-model");
        if (model) model.textContent = "offline";
      });
      return;
    }
    P = "p-";
    try {
      renderMachine(p);
    } finally {
      P = "";
    }
  }

  function render(d) {
    d = d || {};
    P = "";
    renderMachine(d);
    if (peerShown && !(d.peer && typeof d.peer === "object")) {
      d.peer = { name: "", offline: true };   /* the peer's file went away: dim its panes, don't freeze them */
    }
    if (d.peer && typeof d.peer === "object") {
      try {
        showPeer(d);
      } catch (e) {
        P = "";
      }
    }
  }

  function timeNow() {
    var d = new Date();
    try {
      return d.toLocaleTimeString(undefined, {
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit"
      });
    } catch (e) {
      return d.toLocaleTimeString();
    }
  }

  function schedule() {
    if (timer) {
      clearTimeout(timer);
      timer = null;
    }
    if (document.visibilityState === "visible") {
      timer = setTimeout(poll, POLL_MS);
    }
  }

  function poll() {
    if (inFlight) return;
    if (document.visibilityState !== "visible") return;

    inFlight = true;

    fetch(POLL_URL, { cache: "no-store", credentials: "same-origin" })
      .then(function (res) {
        if (res.status === 401 || res.status === 403) {
          location.reload();
          return null;
        }
        if (!res.ok) throw new Error("HTTP " + res.status);
        return res.json();
      })
      .then(function (d) {
        if (!d) return;
        failures = 0;
        render(d);
        var live = $("mon-live");
        if (live) live.classList.remove("mon-off");
        document.body.classList.remove("mon-stale");
        setText("mon-updated", "updated " + timeNow());
      })
      .catch(function () {
        failures++;
        if (failures >= 3) {
          var live = $("mon-live");
          if (live) live.classList.add("mon-off");
          setText("mon-updated", "Reconnecting\u2026");
          document.body.classList.add("mon-stale");
        }
      })
      .then(function () {
        inFlight = false;
        schedule();
      }, function () {
        inFlight = false;
        schedule();
      });
  }

  keepPeerTemplates();

  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible") {
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
      poll();
    } else if (timer) {
      clearTimeout(timer);
      timer = null;
    }
  });

  poll();
})();
