/* Waiting Room TV / Tablet Display (/c/<slug>/display) */
(function () {
  "use strict";
  const {
    $,
    esc,
    formatToken,
    apiFetch,
    clinicSlugFromLocation,
    updateConnectionBanner,
    subscribeClinicEvents,
    getLang,
    setLang,
    speakText,
  } = window.QC;

  const slug = clinicSlugFromLocation();
  const baseApi = `/c/${encodeURIComponent(slug)}/api`;
  $("tvQrImg").src = `/c/${encodeURIComponent(slug)}/qr.svg`;

  let soundEnabled = false;
  let lastAnnouncedToken = null;
  let latestData = null;

  function playChime() {
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;
      const ctx = new AudioCtx();
      const now = ctx.currentTime;
      [523.25, 659.25].forEach((freq, i) => {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = "sine";
        osc.frequency.setValueAtTime(freq, now + i * 0.16);
        gain.gain.setValueAtTime(0.18, now + i * 0.16);
        gain.gain.exponentialRampToValueAtTime(0.001, now + i * 0.16 + 0.35);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(now + i * 0.16);
        osc.stop(now + i * 0.16 + 0.36);
      });
    } catch {
      /* ignore audio context restrictions */
    }
  }

  function applyLang() {
    const hi = getLang() === "hi";
    $("langToggleBtn").textContent = hi ? "English" : "हिन्दी";
    $("soundToggleBtn").textContent = soundEnabled
      ? hi
        ? "🔊 आवाज चालू"
        : "🔊 Sound ON"
      : hi
      ? "🔇 आवाज बंद"
      : "🔇 Sound OFF";
    $("tvNowLabel").textContent = hi ? "अभी अंदर हैं" : "NOW SERVING";
    $("tvNextHeading").textContent = hi ? "अगले नंबर" : "Up next";
    $("tvScanTitle").textContent = hi ? "फोन से टोकन लेने के लिए स्कैन करें" : "Scan to book from your phone";
    $("tvScanSub").textContent = hi ? "या QueueCare पर क्लिनिक कोड डालें" : "Or enter Clinic Code on QueueCare";
    if (latestData) render(latestData);
  }

  function render(data) {
    latestData = data;
    const hi = getLang() === "hi";
    const cfg = data.config;
    const sum = data.summary;
    const mono = (cfg.name || "Q").replace(/[^A-Za-z0-9]/g, "").slice(0, 1).toUpperCase() || "Q";

    document.title = `${cfg.name} Display | QueueCare`;
    $("tvMonogram").textContent = mono;
    $("tvClinicName").textContent = cfg.name;
    $("tvDoctor").textContent = cfg.doctor;
    $("tvHoursPill").textContent = `🕒 ${cfg.hours}`;
    $("tvCodeBadge").textContent = `${hi ? "कोड" : "Code"}: ${data.clinicCode || data.slug}`;
    $("tvCodeText").textContent = `${hi ? "क्लिनिक कोड" : "Clinic Code"}: ${data.clinicCode || data.slug}`;
    $("tvCountPill").textContent = `${sum.waitingCount} ${hi ? "प्रतीक्षा में" : "waiting"}`;

    const openPill = $("tvOpenPill");
    openPill.className = cfg.isOpen ? "teal-pill" : "teal-pill paused";
    openPill.innerHTML = `<span class="dot"></span>${cfg.isOpen ? (hi ? "अभी खुला है" : "Open now") : hi ? "बुकिंग बंद है" : "Bookings paused"}`;

    const ring = $("tvRing");
    if (data.nowServing) {
      ring.classList.remove("idle");
      $("tvToken").textContent = String(data.nowServing.token);
      $("tvPatientName").textContent = data.nowServing.name;
      if (soundEnabled && lastAnnouncedToken !== data.nowServing.token) {
        playChime();
        const phrase = hi
          ? `टोकन नंबर ${data.nowServing.token}, ${data.nowServing.name}, कृपया डॉक्टर के पास जाएं।`
          : `Token number ${data.nowServing.token}, ${data.nowServing.name}, please proceed inside.`;
        speakText(phrase, getLang());
      }
      lastAnnouncedToken = data.nowServing.token;
    } else {
      ring.classList.add("idle");
      $("tvToken").textContent = "—";
      $("tvPatientName").textContent = hi ? "अभी किसी को नहीं बुलाया गया" : "No patient called";
      lastAnnouncedToken = null;
    }

    $("tvWaitMeta").textContent = sum.waitingCount
      ? `${sum.waitingCount} ${hi ? "लोग कतार में" : "waiting"} · ~${sum.approximateWaitMinutes} ${hi ? "मिनट (अनुमानित)" : "min (approx.)"}`
      : hi
      ? "कतार खाली है"
      : "No confirmed queue wait";

    const listEl = $("tvQueueList");
    const nextFive = data.queue.slice(0, 5);
    if (!nextFive.length) {
      listEl.innerHTML = `<div class="empty">${hi ? "अभी कोई मरीज प्रतीक्षा में नहीं है।" : "No confirmed patients waiting."}</div>`;
    } else {
      listEl.innerHTML = nextFive
        .map(
          (item) =>
            `<div class="person">` +
            `<span class="num" style="font-size:18px;width:50px;height:50px;">${esc(formatToken(item.token))}</span>` +
            `<span class="pinfo"><strong style="font-size:18px;">${esc(item.name)}</strong><small>${esc(item.reason)}</small></span>` +
            `</div>`
        )
        .join("");
    }
  }

  $("langToggleBtn").addEventListener("click", () => {
    setLang(getLang() === "hi" ? "en" : "hi");
    applyLang();
  });

  $("soundToggleBtn").addEventListener("click", () => {
    soundEnabled = !soundEnabled;
    if (soundEnabled) playChime();
    applyLang();
  });

  async function refresh() {
    try {
      const data = await apiFetch(`${baseApi}/public/state`);
      updateConnectionBanner($("connBanner"), false);
      render(data);
    } catch {
      updateConnectionBanner($("connBanner"), true);
    }
  }

  applyLang();
  refresh();
  const sse = subscribeClinicEvents(slug, refresh);
  setInterval(() => {
    if (!document.hidden && !sse.isOpen()) refresh();
  }, 15000);
})();
