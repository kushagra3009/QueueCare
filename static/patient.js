/* Private Patient Status Tracker (/c/<slug>/patient/<key> or /patient/<key>?clinic=<slug>) */
(function () {
  "use strict";
  const {
    $,
    formatToken,
    formatTime,
    statusInfo,
    apiFetch,
    clinicSlugFromLocation,
    updateConnectionBanner,
    subscribeClinicEvents,
    getLang,
    setLang,
    localizeError,
    speakText,
    toast,
  } = window.QC;

  function parseRoute() {
    const scoped = location.pathname.match(/^\/c\/([a-z0-9-]+)\/patient\/([A-Za-z0-9_-]{30,80})\/?$/);
    if (scoped) {
      return { slug: scoped[1], key: scoped[2] };
    }
    const legacy = location.pathname.match(/^\/patient\/([A-Za-z0-9_-]{30,80})\/?$/);
    if (legacy) {
      return { slug: clinicSlugFromLocation(), key: legacy[1] };
    }
    return null;
  }

  const route = parseRoute();
  if (!route) {
    $("pStatusBanner").className = "banner danger";
    $("pStatusBanner").textContent = "This private booking link is invalid.";
    return;
  }

  const baseApi = `/c/${encodeURIComponent(route.slug)}/api`;
  $("backToClinicLink").href = `/c/${encodeURIComponent(route.slug)}`;
  if (!("speechSynthesis" in window)) {
    $("speakBtn").classList.add("hidden");
  }

  const STEP_ORDER = ["requested", "confirmed", "called", "done"];
  let latestPatientData = null;

  function applyLangLabels() {
    const hi = getLang() === "hi";
    $("langToggleBtn").textContent = hi ? "English" : "हिन्दी";
    $("backToClinicLink").textContent = hi ? "लाइव कतार" : "Clinic queue";
    $("step1").textContent = hi ? "1. अनुरोध भेजा" : "1. Requested";
    $("step2").textContent = hi ? "2. पक्का हुआ" : "2. Confirmed";
    $("step3").textContent = hi ? "3. आपकी बारी" : "3. Your Turn";
    $("step4").textContent = hi ? "4. पूरा हुआ" : "4. Completed";
    $("lblAhead").textContent = hi ? "आपसे आगे लोग" : "patients ahead";
    $("lblApprox").textContent = hi ? "अनुमानित इंतजार*" : "approx. wait*";
    $("lblNow").textContent = hi ? "अभी अंदर" : "now serving";
    $("pWaitNote").textContent = hi
      ? "*यह केवल अनुमानित समय है। यह पेज हर 5 सेकंड में अपने आप अपडेट होता है।"
      : "*Approximate estimate only. Auto-refreshes every 5 seconds.";
    $("pCancelBtn").textContent = hi ? "मेरा टोकन रद्द करें" : "Cancel my booking";
    $("speakBtn").textContent = hi ? "🔊 सुनें" : "🔊 Listen";
    if (latestPatientData) renderPatient(latestPatientData);
  }

  function renderPatient(data) {
    latestPatientData = data;
    const hi = getLang() === "hi";
    const b = data.booking;
    const c = data.clinic;
    const q = data.queuePosition;
    const info = statusInfo(b.status);
    const mono = (c.name || "Q").replace(/[^A-Za-z0-9]/g, "").slice(0, 1).toUpperCase() || "Q";
    const shiftStr =
      b.shift === "morning"
        ? hi
          ? " · सुबह"
          : " · Morning"
        : b.shift === "evening"
        ? hi
          ? " · शाम"
          : " · Evening"
        : "";

    document.title = `Token ${formatToken(b.token)} · ${c.name} | QueueCare`;
    $("pMonogram").textContent = mono;
    $("pClinicName").textContent = c.name;
    $("pTitle").textContent = `${b.name} · ${b.reason}${shiftStr}`;
    $("pClinicMeta").textContent = `${c.doctor} · ${c.hours}`;
    $("pToken").textContent = formatToken(b.token);

    const callLink = $("callClinicLink");
    if (c.whatsapp) {
      callLink.classList.remove("hidden");
      callLink.href = `tel:${c.whatsapp}`;
      callLink.textContent = hi ? `क्लिनिक कॉल करें (${c.whatsapp})` : `Call clinic (${c.whatsapp})`;
    } else {
      callLink.classList.add("hidden");
    }

    const banner = $("pStatusBanner");
    if (b.status === "requested") {
      banner.className = "banner warn";
      banner.textContent = hi
        ? "आपका अनुरोध मिल गया है। कृपया क्लिनिक से मंजूरी मिलने का इंतजार करें, अभी घर से न निकलें।"
        : "Request received. Please wait for clinic approval before travelling.";
    } else if (b.status === "confirmed") {
      banner.className = "banner";
      banner.textContent = hi
        ? "आपका टोकन पक्का हो गया है। अपनी बारी पर नजर रखें और समय के पास पहुंचने पर क्लिनिक आएं।"
        : "Your booking is confirmed. Watch your queue position and arrive shortly before your turn.";
    } else if (b.status === "called") {
      banner.className = "banner info";
      banner.textContent = hi
        ? "अभी आपकी बारी है! कृपया डॉक्टर के कमरे में जाएं।"
        : "It is your turn now! Please proceed to the consultation room.";
    } else if (b.status === "done") {
      banner.className = "banner";
      banner.textContent = hi
        ? "आपकी जांच पूरी हो गई है। आने के लिए धन्यवाद।"
        : "Consultation completed. Thank you for visiting.";
    } else {
      banner.className = "banner danger";
      banner.textContent = hi ? `स्थिति: ${info.hiLabel}` : `Booking status: ${info.label}.`;
    }

    const activeIdx = STEP_ORDER.indexOf(b.status);
    document.querySelectorAll("#pStepper .step-item").forEach((el) => {
      const stepIdx = STEP_ORDER.indexOf(el.dataset.step);
      el.classList.remove("done", "current");
      if (activeIdx >= 0) {
        if (stepIdx < activeIdx) el.classList.add("done");
        else if (stepIdx === activeIdx) el.classList.add("current");
      }
    });

    $("pAhead").textContent =
      b.status === "requested" || b.status === "confirmed" ? String(q.aheadCount) : "—";
    $("pWait").textContent =
      b.status === "requested" || b.status === "confirmed"
        ? `~${q.approximateWaitMinutes} ${hi ? "मिनट" : "min"}`
        : "—";
    $("pNowServing").textContent =
      q.nowServingToken !== null ? formatToken(q.nowServingToken) : "—";

    $("pMetaDetails").textContent = hi
      ? `तारीख: ${b.day} · स्थिति: ${info.hiLabel} · अंतिम अपडेट: ${formatTime(b.updatedAt)}`
      : `Visit date: ${b.day} · Status: ${info.label} · Last updated: ${formatTime(b.updatedAt)}`;

    $("pCancelRow").classList.toggle(
      "hidden",
      b.status !== "requested" && b.status !== "confirmed"
    );
  }

  $("langToggleBtn").addEventListener("click", () => {
    setLang(getLang() === "hi" ? "en" : "hi");
    applyLangLabels();
  });

  $("speakBtn").addEventListener("click", () => {
    if (!latestPatientData) return;
    const lang = getLang();
    const b = latestPatientData.booking;
    const q = latestPatientData.queuePosition;
    const info = statusInfo(b.status);
    const msg =
      lang === "hi"
        ? `${b.name}, आपका टोकन नंबर ${b.token} है। स्थिति: ${info.hiLabel}। आपसे आगे ${q.aheadCount} लोग हैं।`
        : `${b.name}, your token number is ${b.token}. Status: ${info.label}. ${q.aheadCount} patients ahead of you.`;
    if (!speakText(msg, lang)) {
      toast("Audio readout is not supported on this browser.");
    }
  });

  async function refresh() {
    try {
      const data = await apiFetch(`${baseApi}/patient/${encodeURIComponent(route.key)}`);
      updateConnectionBanner($("connBanner"), false);
      renderPatient(data);
    } catch (err) {
      if (!err.status) {
        updateConnectionBanner($("connBanner"), true);
      } else {
        $("pStatusBanner").className = "banner danger";
        $("pStatusBanner").textContent = localizeError(err);
        $("pCancelRow").classList.add("hidden");
      }
    }
  }

  $("pCancelBtn").addEventListener("click", async () => {
    const hi = getLang() === "hi";
    const ok = confirm(
      hi ? "क्या आप वाकई अपना टोकन रद्द करना चाहते हैं?" : "Are you sure you want to cancel your booking?"
    );
    if (!ok) return;
    try {
      await apiFetch(`${baseApi}/patient/${encodeURIComponent(route.key)}/cancel`, {
        method: "POST",
        body: {},
      });
      toast(hi ? "टोकन रद्द हो गया।" : "Booking cancelled.");
      await refresh();
    } catch (err) {
      toast(localizeError(err));
    }
  });

  applyLangLabels();
  refresh();
  const sse = subscribeClinicEvents(route.slug, refresh);
  setInterval(() => {
    if (!document.hidden && !sse.isOpen()) refresh();
  }, 10000);
})();
