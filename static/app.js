(() => {
  const resStamp = document.getElementById("res-stamp");
  const resError = document.getElementById("res-error");
  const resNote = document.getElementById("res-note");
  const resCpuBody = document.getElementById("res-cpu-body");
  const resGpuBody = document.getElementById("res-gpu-body");
  const cardCpu = document.getElementById("card-cpu");
  const cardGpu = document.getElementById("card-gpu");
  const cardWindows = document.getElementById("card-windows");
  let lastResources = null;

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function escapeAttr(s) {
    return escapeHtml(s).replace(/'/g, "&#39;");
  }

  async function api(path) {
    const res = await fetch(path, { headers: { "Content-Type": "application/json" } });
    let data = null;
    try {
      data = await res.json();
    } catch {
      data = null;
    }
    if (!res.ok) {
      const detail = (data && (data.detail || data.message)) || res.statusText;
      throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    }
    return data;
  }

  function formatBytes(n) {
    const v = Number(n);
    if (!Number.isFinite(v) || v < 0) return "—";
    const gib = 1024 ** 3;
    const mib = 1024 ** 2;
    if (v >= gib) return `${(v / gib).toFixed(v >= 10 * gib ? 1 : 2)} GiB`;
    if (v >= mib) return `${(v / mib).toFixed(v >= 10 * mib ? 0 : 1)} MiB`;
    if (v >= 1024) return `${Math.round(v / 1024)} KiB`;
    return `${Math.round(v)} B`;
  }

  function formatPct(n) {
    const v = Number(n);
    if (!Number.isFinite(v)) return "—";
    return `${v.toFixed(v >= 10 ? 0 : 1)}%`;
  }

  function barLevel(pct) {
    const v = Number(pct);
    if (!Number.isFinite(v)) return "";
    if (v >= 90) return "danger";
    if (v >= 70) return "warn";
    return "";
  }

  function setBar(id, pct) {
    const el = document.getElementById(id);
    if (!el) return;
    const v = Number(pct);
    const width = Number.isFinite(v) ? Math.max(0, Math.min(100, v)) : 0;
    el.style.width = `${width}%`;
    el.classList.remove("warn", "danger");
    const level = barLevel(pct);
    if (level) el.classList.add(level);
  }

  function setText(id, text) {
    const el = document.getElementById(id);
    if (el) el.textContent = text;
  }

  function renderCpuRows(rows) {
    if (!rows || !rows.length) {
      resCpuBody.innerHTML = `<tr><td colspan="4" class="res-empty">当前无占用 ≥ 1% 的进程</td></tr>`;
      return;
    }
    resCpuBody.innerHTML = rows
      .map((p) => {
        const name = escapeHtml(p.name || "");
        return `<tr>
          <td class="mono">${escapeHtml(p.pid)}</td>
          <td class="name" title="${escapeAttr(p.name || "")}">${name}</td>
          <td class="num">${escapeHtml(formatPct(p.cpu))}</td>
          <td class="num">${escapeHtml(formatBytes(p.rss_bytes))}</td>
        </tr>`;
      })
      .join("");
  }

  function renderGpuRows(rows) {
    if (!rows || !rows.length) {
      resGpuBody.innerHTML = `<tr><td colspan="4" class="res-empty">当前无 GPU 进程</td></tr>`;
      return;
    }
    resGpuBody.innerHTML = rows
      .map((p) => {
        const name = escapeHtml(p.name || "");
        const kind = p.type === "G" ? "图形" : p.type === "C" ? "计算" : p.type || "—";
        return `<tr>
          <td class="mono">${escapeHtml(p.pid)}</td>
          <td>${escapeHtml(kind)}</td>
          <td class="name" title="${escapeAttr(p.name || "")}">${name}</td>
          <td class="num">${escapeHtml(formatBytes(p.gpu_mem_bytes))}</td>
        </tr>`;
      })
      .join("");
  }

  function formatGhz(mhz) {
    const v = Number(mhz);
    if (!Number.isFinite(v) || v <= 0) return "—";
    return `${(v / 1000).toFixed(2)} GHz`;
  }

  function formatTemp(c) {
    const v = Number(c);
    if (!Number.isFinite(v)) return "—";
    return `${v.toFixed(v >= 10 ? 0 : 1)}°C`;
  }

  function setLevel(el, level) {
    if (!el) return;
    el.classList.remove("warn", "danger", "ok");
    if (level) el.classList.add(level);
  }

  function tempLevel(c, warnAt, dangerAt) {
    const v = Number(c);
    if (!Number.isFinite(v)) return "";
    if (v >= dangerAt) return "danger";
    if (v >= warnAt) return "warn";
    return "ok";
  }

  function gpuTempLevel(c) {
    return tempLevel(c, 75, 85);
  }

  function formatRtt(ms) {
    const v = Number(ms);
    if (!Number.isFinite(v) || v < 0) return "—";
    return `${v.toFixed(v >= 10 ? 0 : 1)} ms`;
  }

  function renderWindows(win) {
    const data = win || {};
    const host = data.host || "192.168.1.2";
    const state = data.state || (data.online ? "unknown" : "offline");
    const labels = {
      offline: "离线",
      in_use: "使用中",
      locked: "锁屏",
      unknown: "状态未知",
    };
    setText("res-win-state", labels[state] || "—");
    setText("res-win-meta", host);
    setText("res-win-host", data.hostname || "—");
    setText("res-win-user", data.user ? `用户 ${data.user}` : "用户未知");
    setText("res-win-rtt", data.online ? formatRtt(data.rtt_ms) : "无响应");
    if (!data.online) {
      setText("res-win-link", data.detail || "Ping 失败");
    } else if (data.ssh_ok) {
      setText("res-win-link", "Ping 通 · SSH 正常");
    } else {
      setText("res-win-link", data.detail || "在线 · SSH 失败");
    }

    const lamp = document.getElementById("res-win-lamp");
    if (lamp) {
      lamp.classList.remove("green", "gray", "amber", "red");
      if (state === "in_use") lamp.classList.add("green");
      else if (state === "locked") lamp.classList.add("amber");
      else if (state === "unknown") lamp.classList.add("amber");
      else lamp.classList.add("gray");
    }
    setLevel(cardWindows, state === "offline" ? "" : state === "in_use" ? "ok" : "warn");
  }

  function renderResources(data) {
    lastResources = data;
    const cpu = data.cpu || {};
    const gpu = data.gpu || {};
    const mem = data.memory || {};
    const vram = data.vram || {};
    const temps = data.temps || {};

    setText("res-cpu-pct", formatPct(cpu.util));
    setBar("res-cpu-bar", cpu.util);
    const load = cpu.load1 == null ? "—" : Number(cpu.load1).toFixed(2);
    setText("res-cpu-meta", `${cpu.cores || "—"} 核 · 负载 ${load}`);

    setText("res-cpu-freq", formatGhz(cpu.freq_mhz));
    if (cpu.freq_min_mhz != null && cpu.freq_max_mhz != null) {
      setText(
        "res-cpu-freq-sub",
        cpu.freq_min_mhz === cpu.freq_max_mhz
          ? "各核一致"
          : `${formatGhz(cpu.freq_min_mhz)} – ${formatGhz(cpu.freq_max_mhz)}`
      );
    } else {
      setText("res-cpu-freq-sub", "平均频率");
    }

    const throttleFact = document.getElementById("fact-cpu-throttle");
    if (cpu.throttled == null) {
      setText("res-cpu-throttle", "—");
      setText("res-cpu-throttle-sub", "无法读取");
      setLevel(throttleFact, "");
      setLevel(cardCpu, "");
    } else if (cpu.throttled) {
      setText("res-cpu-throttle", "是");
      const reasons = cpu.throttle_reasons || [];
      setText(
        "res-cpu-throttle-sub",
        reasons.includes("perf_limited") ? "固件限制性能" : "频率上限被压低"
      );
      setLevel(throttleFact, "danger");
      setLevel(cardCpu, "danger");
    } else {
      setText("res-cpu-throttle", "否");
      setText("res-cpu-throttle-sub", "频率上限正常");
      setLevel(throttleFact, "ok");
      setLevel(cardCpu, "");
    }

    setText("res-gpu-pct", formatPct(gpu.util));
    setBar("res-gpu-bar", gpu.util);
    const gpuBits = [];
    if (gpu.clock_mhz != null) gpuBits.push(`${gpu.clock_mhz} MHz`);
    if (gpu.name) gpuBits.push(gpu.name);
    setText("res-gpu-meta", gpuBits.join(" · ") || (data.gpu ? "使用率" : "GPU 不可用"));

    setText("res-gpu-temp", formatTemp(gpu.temp_c));
    const gpuPowerBits = [];
    if (gpu.power_w != null) gpuPowerBits.push(`${Number(gpu.power_w).toFixed(1)} W`);
    setText("res-gpu-power", gpuPowerBits.join(" · ") || "芯片");
    setLevel(document.getElementById("fact-gpu-temp"), gpuTempLevel(gpu.temp_c));

    setText("res-nvme-temp", formatTemp(temps.nvme_c));
    setLevel(document.getElementById("fact-nvme"), tempLevel(temps.nvme_c, 70, 80));

    setText("res-acpi-temp", formatTemp(temps.acpi_max_c));
    setLevel(document.getElementById("fact-acpi"), tempLevel(temps.acpi_max_c, 80, 90));

    const thermalFact = document.getElementById("fact-gpu-thermal");
    let gpuCardLevel = "";
    if (!data.gpu || gpu.thermal_throttle == null) {
      setText("res-gpu-thermal", "—");
      setText("res-gpu-thermal-sub", "无法读取");
      setLevel(thermalFact, "");
    } else if (gpu.thermal_throttle) {
      setText("res-gpu-thermal", "是");
      const bits = [];
      if (gpu.hw_thermal_slowdown) bits.push("硬件");
      if (gpu.sw_thermal_slowdown) bits.push("软件");
      setText("res-gpu-thermal-sub", bits.join(" / ") || "Thermal Slowdown");
      setLevel(thermalFact, "danger");
      gpuCardLevel = "danger";
    } else {
      setText("res-gpu-thermal", "否");
      setText("res-gpu-thermal-sub", "未触发热降频");
      setLevel(thermalFact, "ok");
    }
    const hottest = [gpuTempLevel(gpu.temp_c), tempLevel(temps.nvme_c, 70, 80), tempLevel(temps.acpi_max_c, 80, 90)];
    if (!gpuCardLevel && hottest.includes("danger")) gpuCardLevel = "danger";
    else if (!gpuCardLevel && hottest.includes("warn")) gpuCardLevel = "warn";
    setLevel(cardGpu, gpuCardLevel);

    setText("res-mem-pct", formatPct(mem.util));
    setBar("res-mem-bar", mem.util);
    setText(
      "res-mem-meta",
      `${formatBytes(mem.used_bytes)} / ${formatBytes(mem.total_bytes)}`
    );

    if (data.vram) {
      setText("res-vram-pct", formatPct(vram.util));
      setBar("res-vram-bar", vram.util);
      setText(
        "res-vram-meta",
        `${formatBytes(vram.used_bytes)} / ${formatBytes(vram.total_bytes)}`
      );
    } else {
      setText("res-vram-pct", "—");
      setBar("res-vram-bar", 0);
      setText("res-vram-meta", "GPU 内存不可用");
    }

    if (resNote) {
      resNote.hidden = data.memory_arch !== "uma" && !(vram && vram.arch === "uma");
    }

    renderWindows(data.windows);
    renderCpuRows(data.cpu_processes || []);
    renderGpuRows(data.gpu_processes || []);

    const stamp = data.ts
      ? new Date(data.ts * 1000).toLocaleTimeString("zh-CN", { hour12: false })
      : new Date().toLocaleTimeString("zh-CN", { hour12: false });
    resStamp.textContent = `更新于 ${stamp}`;
    resStamp.classList.remove("stale");
    resError.hidden = true;
    resError.textContent = "";
  }

  async function refreshResources() {
    try {
      const data = await api("/api/resources");
      renderResources(data);
    } catch (e) {
      if (lastResources) {
        resStamp.classList.add("stale");
        resError.hidden = false;
        resError.textContent = `刷新失败：${e.message}`;
      } else {
        resStamp.textContent = "采集失败";
        resError.hidden = false;
        resError.textContent = e.message;
      }
    }
  }

  refreshResources();
  setInterval(() => {
    refreshResources();
  }, 5000);
})();
