/* Patient Booking & Live Queue Page (/c/<slug>) */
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
    attachIndianMobileInput,
    getLang,
    setLang,
    localizeError,
    toast,
  } = window.QC;

  const slug = clinicSlugFromLocation();
  const baseApi = `/c/${encodeURIComponent(slug)}/api`;
  const savedKey = "qc_my_token:" + slug;
  $("receptionNavLink").href = `/c/${encodeURIComponent(slug)}/reception`;
  $("pwaManifest").href = `/c/${encodeURIComponent(slug)}/manifest.webmanifest`;
  $("pwaIcon").href = `/c/${encodeURIComponent(slug)}/icon.svg`;

  let latestData = null;
  let lastBookingResult = null;
  let hasTwoShifts = false;
  let selectedDay = "";
  let daysInitializedFor = "";

  const phoneInput = $("patientPhone");
  const validatePhone = attachIndianMobileInput(phoneInput, {
    boxEl: $("phoneBox"),
    errorEl: $("phoneError"),
    required: true,
  });

  function shiftText(shift, hi) {
    if (shift === "morning") return hi ? "सुबह" : "Morning";
    if (shift === "evening") return hi ? "शाम" : "Evening";
    return "";
  }

  function addDays(isoDate, delta) {
    const [y, m, d] = isoDate.split("-").map(Number);
    const dt = new Date(Date.UTC(y, m - 1, d + delta));
    return dt.toISOString().slice(0, 10);
  }

  function populateDaySelect(todayStr) {
    const hi = getLang() === "hi";
    const sel = $("patientDay");
    const cur = selectedDay || todayStr;
    const labels = [
      { delta: 0, en: `Today (${todayStr})`, hi: `आज (${todayStr})` },
      { delta: 1, en: `Tomorrow (${addDays(todayStr, 1)})`, hi: `कल (${addDays(todayStr, 1)})` },
      { delta: 2, en: addDays(todayStr, 2), hi: addDays(todayStr, 2) },
      { delta: 3, en: addDays(todayStr, 3), hi: addDays(todayStr, 3) },
    ];
    sel.innerHTML = labels
      .map((item) => {
        const val = addDays(todayStr, item.delta);
        return `<option value="${val}">${esc(hi ? item.hi : item.en)}</option>`;
      })
      .join("");
    sel.value = cur;
    selectedDay = sel.value;
    daysInitializedFor = todayStr;
  }

  function renderSavedDeviceBanner(today) {
    const box = $("savedDeviceBooking");
    let saved = null;
    try {
      saved = JSON.parse(localStorage.getItem(savedKey) || "null");
    } catch {
      saved = null;
    }
    if (!saved || !saved.day || saved.day < today || !saved.patientUrl) {
      box.classList.add("hidden");
      return;
    }
    const hi = getLang() === "hi";
    box.classList.remove("hidden");
    box.innerHTML =
      `<strong>${hi ? "इस फोन पर आपका टोकन:" : "Your saved token:"} ${esc(formatToken(saved.token))} (${esc(saved.name)} · ${esc(saved.day)})</strong>` +
      `<div class="actions-row">` +
      `<a class="btn primary sm" href="${esc(saved.patientUrl)}">${hi ? "अपनी स्थिति देखें" : "Open status page"}</a>` +
      `</div>`;
  }

  function applyStaticLang() {
    const hi = getLang() === "hi";
    $("langToggleBtn").textContent = hi ? "English" : "हिन्दी";
    $("receptionNavLink").textContent = hi ? "रिसेप्शन" : "Reception";
    $("allClinicsLink").textContent = hi ? "होम" : "Home";
    $("formHeading").textContent = hi ? "अपना टोकन बुक करें" : "Book your token";
    $("lblName").textContent = hi ? "पूरा नाम" : "Full name";
    $("lblPhone").textContent = hi ? "मोबाइल नंबर (+91)" : "Mobile number (+91)";
    $("lblDay").textContent = hi ? "दिखाने की तारीख" : "Visit date";
    $("lblShift").textContent = hi ? "शिफ्ट चुनें" : "Clinic shift";
    $("lblReason").textContent = hi ? "दिखाने का कारण" : "Reason for visit";
    $("strip1").textContent = hi ? "यहाँ बुक करें" : "Book here";
    $("strip2").textContent = hi ? "टोकन पाएं" : "Get your token";
    $("strip3").textContent = hi ? "बारी आने पर आएं" : "Come when called";
    $("lblNowServing").textContent = hi ? "अभी अंदर हैं" : "Now Serving";
    $("lblUpNext").textContent = hi ? "प्रतीक्षा सूची" : "Waiting list";
    $("waitDisclaimer").textContent = hi
      ? "*अनुमानित समय केवल मार्गदर्शन के लिए है। क्लिनिक से मंजूरी मिलने के बाद ही घर से निकलें।"
      : "*Wait times are approximate estimates only. Wait for clinic approval before leaving home.";

    if (daysInitializedFor) populateDaySelect(daysInitializedFor);
    if (latestData) renderState(latestData);
    if (lastBookingResult) renderBookingConfirmation(lastBookingResult);
  }

  function renderState(data) {
    latestData = data;
    const hi = getLang() === "hi";
    const cfg = data.config;
    const summary = data.summary;
    const mono = (cfg.name || "Q").replace(/[^A-Za-z0-9]/g, "").slice(0, 1).toUpperCase() || "Q";

    if (daysInitializedFor !== data.today) {
      populateDaySelect(data.today);
    }

    hasTwoShifts = String(cfg.hours || "").includes("·");
    $("shiftField").classList.toggle("hidden", !hasTwoShifts);

    document.title = `${cfg.name} | QueueCare`;
    $("clinicMonogram").textContent = mono;
    $("clinicName").textContent = cfg.name;
    $("clinicDoctor").textContent = cfg.doctor;
    $("hoursPill").textContent = `🕒 ${cfg.hours}`;
    $("clinicCodeBadge").textContent = `${hi ? "कोड" : "Code"}: ${data.clinicCode || data.slug}`;
    $("slotsPill").textContent = hi
      ? `${summary.remainingCapacity} जगह बाकी`
      : `${summary.remainingCapacity} left`;
    $("pendingHint").textContent = `${summary.pendingCount} ${hi ? "मंजूरी बाकी" : "awaiting approval"}`;

    renderSavedDeviceBanner(data.today);

    const hBanner = $("holidayBanner");
    const isHoliday = Boolean(data.holiday && data.holiday.isHoliday);
    if (isHoliday) {
      hBanner.classList.remove("hidden");
      hBanner.textContent = hi
        ? `${data.selectedDay} को क्लिनिक बंद है (${data.holiday.reason})। कृपया दूसरी तारीख चुनें।`
        : `Clinic is closed on ${data.selectedDay}: ${data.holiday.reason}`;
    } else {
      hBanner.classList.add("hidden");
    }

    const badge = $("openStatusBadge");
    const submitBtn = $("bookingSubmitBtn");
    if (!cfg.isOpen) {
      badge.className = "teal-pill paused";
      badge.innerHTML = `<span class="dot"></span>${hi ? "बुकिंग बंद है" : "Bookings paused"}`;
      submitBtn.disabled = true;
      submitBtn.textContent = hi ? "बुकिंग अभी बंद है" : "Bookings currently paused";
    } else if (isHoliday) {
      badge.className = "teal-pill paused";
      badge.innerHTML = `<span class="dot"></span>${hi ? "अवकाश" : "Closed on date"}`;
      submitBtn.disabled = true;
      submitBtn.textContent = hi ? "इस तारीख को क्लिनिक बंद है" : "Clinic closed on selected date";
    } else {
      badge.className = "teal-pill";
      badge.innerHTML = `<span class="dot"></span>${hi ? "अभी खुला है" : "Open now"}`;
      submitBtn.disabled = summary.remainingCapacity <= 0;
      submitBtn.textContent =
        summary.remainingCapacity <= 0
          ? hi
            ? "इस दिन के टोकन पूरे हो गए"
            : "Capacity full for date"
          : hi
          ? "टोकन बुक करें"
          : "Book & Get Token";
    }

    const ring = $("publicRingCircle");
    if (data.nowServing) {
      ring.classList.remove("idle");
      $("nowServingToken").textContent = String(data.nowServing.token);
      $("nowServingName").textContent = data.nowServing.name;
    } else {
      ring.classList.add("idle");
      $("nowServingToken").textContent = "—";
      $("nowServingName").textContent = hi ? "अभी कोई नहीं बुलाया गया" : "No patient called";
    }

    const activeShift = hasTwoShifts ? $("patientShift").value : "all";
    const activeSum =
      activeShift !== "all" && data.shiftSummaries && data.shiftSummaries[activeShift]
        ? data.shiftSummaries[activeShift]
        : summary;

    $("waitSummaryMeta").textContent = activeSum.waitingCount
      ? `${activeSum.waitingCount} ${hi ? "लोग कतार में" : "waiting"} · ~${activeSum.approximateWaitMinutes} ${hi ? "मिनट (अनुमानित)" : "min (approx.)"}`
      : hi
      ? "अभी कोई कतार नहीं"
      : "No confirmed queue wait";

    const listEl = $("publicQueueList");
    if (!data.queue.length) {
      listEl.innerHTML = `<div class="empty">${hi ? "इस समय कोई पक्का मरीज प्रतीक्षा में नहीं है।" : "No confirmed patients waiting."}</div>`;
    } else {
      const minsPer = cfg.minutesPerPatient || 10;
      listEl.innerHTML = data.queue
        .map((item, idx) => {
          const approxMin = idx * minsPer;
          const sLabel = shiftText(item.shift, hi);
          return (
            `<div class="person">` +
            `<span class="num">${esc(formatToken(item.token))}</span>` +
            `<span class="pinfo"><strong>${esc(item.name)}</strong><small>${idx} ${hi ? "आगे" : "ahead"} · ~${approxMin} ${hi ? "मिनट (अनुमानित)" : "min (approx.)"}${sLabel ? " · " + esc(sLabel) : ""}</small></span>` +
            `</div>`
          );
        })
        .join("");
    }
  }

  function renderBookingConfirmation(res) {
    lastBookingResult = res;
    const hi = getLang() === "hi";
    const absUrl = location.origin + res.patientUrl;
    const clinicWa = (latestData && latestData.config && latestData.config.whatsapp) || "";
    const waDigits = clinicWa.replace(/\D/g, "");
    const waText = encodeURIComponent(
      `New token request — ${latestData?.config?.name || ""}\nDate: ${res.day}\nToken: #${res.token}\nName: ${res.submittedName || ""}\nReason: ${res.submittedReason || ""}`
    );
    const waLinkHtml = waDigits
      ? `<a class="btn wa sm" href="https://wa.me/${esc(waDigits)}?text=${waText}" target="_blank" rel="noopener">WhatsApp clinic</a>`
      : "";

    const resultBox = $("bookingResult");
    resultBox.classList.remove("hidden");
    resultBox.className = "banner info";
    resultBox.innerHTML =
      `<strong>${hi ? "टोकन अनुरोध मिल गया · टोकन" : "Request received · Token"} ${esc(formatToken(res.token))} (${esc(res.day)})</strong><br>` +
      `${hi ? "स्थिति: <strong>क्लिनिक की मंजूरी बाकी है</strong>। नीचे अपनी स्थिति देखें:" : "Status: <strong>Waiting for clinic approval</strong>. Open your private tracking page:"}` +
      `<div class="actions-row">` +
      `<a class="btn primary sm" href="${esc(res.patientUrl)}">${hi ? "अपनी स्थिति देखें" : "Open status page"}</a>` +
      `<button class="btn soft sm" type="button" id="copyPatientLinkBtn">${hi ? "लिंक कॉपी करें" : "Copy link"}</button>` +
      waLinkHtml +
      `</div>`;

    $("copyPatientLinkBtn").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(absUrl);
        toast(hi ? "लिंक कॉपी हो गया।" : "Private tracking link copied.");
      } catch {
        toast("Copy failed; select the link manually.");
      }
    });
  }

  $("langToggleBtn").addEventListener("click", () => {
    setLang(getLang() === "hi" ? "en" : "hi");
    applyStaticLang();
  });

  $("patientDay").addEventListener("change", () => {
    selectedDay = $("patientDay").value;
    refresh();
  });

  $("patientShift").addEventListener("change", () => {
    refresh();
  });

  async function refresh() {
    try {
      const qs = new URLSearchParams();
      if (selectedDay) qs.set("day", selectedDay);
      if (hasTwoShifts && $("patientShift").value) qs.set("shift", $("patientShift").value);
      const suffix = qs.toString() ? `?${qs.toString()}` : "";
      const data = await apiFetch(`${baseApi}/public/state${suffix}`);
      updateConnectionBanner($("connBanner"), false);
      renderState(data);
    } catch (err) {
      if (!err.status) {
        updateConnectionBanner($("connBanner"), true);
      } else {
        toast(localizeError(err));
      }
    }
  }

  $("bookingForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const hi = getLang() === "hi";
    const errEl = $("bookingError");
    errEl.textContent = "";
    if (!validatePhone()) {
      errEl.textContent = hi
        ? "6–9 से शुरू होने वाला सही 10 अंकों का मोबाइल नंबर लिखें।"
        : "Enter a valid 10-digit Indian mobile number starting with 6–9.";
      return;
    }

    const nameVal = $("patientName").value.trim();
    const reasonVal = $("patientReason").value;
    const shiftVal = hasTwoShifts ? $("patientShift").value : "all";
    const dayVal = $("patientDay").value || undefined;
    const btn = $("bookingSubmitBtn");
    btn.disabled = true;
    try {
      const res = await apiFetch(`${baseApi}/bookings`, {
        method: "POST",
        body: {
          name: nameVal,
          phone: phoneInput.value.trim(),
          reason: reasonVal,
          shift: shiftVal,
          day: dayVal,
        },
      });
      res.submittedName = nameVal;
      res.submittedReason = reasonVal;
      try {
        localStorage.setItem(
          savedKey,
          JSON.stringify({
            token: res.token,
            name: nameVal,
            patientUrl: res.patientUrl,
            day: res.day,
          })
        );
      } catch {
        /* ignore */
      }
      $("bookingForm").reset();
      if (dayVal) $("patientDay").value = dayVal;
      renderBookingConfirmation(res);
      toast(hi ? "टोकन अनुरोध भेज दिया गया।" : "Booking request submitted.");
      await refresh();
    } catch (err) {
      errEl.textContent = localizeError(err);
    } finally {
      btn.disabled = false;
    }
  });

  applyStaticLang();
  refresh();
  const sse = subscribeClinicEvents(slug, refresh);
  setInterval(() => {
    if (!document.hidden && !sse.isOpen()) refresh();
  }, 10000);
})();
