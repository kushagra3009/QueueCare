/* Receptionist Console (/c/<slug>/reception) */
(function () {
  "use strict";
  const {
    $,
    esc,
    formatToken,
    formatTime,
    statusInfo,
    toast,
    clinicSlugFromLocation,
    updateConnectionBanner,
    subscribeClinicEvents,
    apiFetch,
    attachIndianMobileInput,
    initHoursPicker,
    getLang,
    setLang,
    localizeError,
  } = window.QC;

  const slug = clinicSlugFromLocation();
  const baseApi = `/c/${encodeURIComponent(slug)}/api`;
  $("patientViewLink").href = `/c/${encodeURIComponent(slug)}`;
  $("printPosterLink").href = `/c/${encodeURIComponent(slug)}/poster`;
  $("tvDisplayLink").href = `/c/${encodeURIComponent(slug)}/display`;
  $("exportCsvLink").href = `${baseApi}/staff/export.csv`;
  $("downloadBackupLink").href = `${baseApi}/staff/backup.sqlite3`;
  $("pwaManifest").href = `/c/${encodeURIComponent(slug)}/manifest.webmanifest`;
  $("pwaIcon").href = `/c/${encodeURIComponent(slug)}/icon.svg`;

  const state = {
    signedIn: false,
    dashboard: null,
    activeTab: "desk",
    settingsPopulated: false,
    hasTwoShifts: false,
    selectedDay: "",
    daysInitializedFor: "",
    editingBookingId: 0,
  };

  const sWaInput = $("sWhatsapp");
  const validateSettingsWa = attachIndianMobileInput(sWaInput, {
    boxEl: $("sWaBox"),
    errorEl: $("sWaError"),
    required: false,
  });

  const wPhoneInput = $("wPhone");
  const validateWalkinPhone = attachIndianMobileInput(wPhoneInput, {
    boxEl: $("wPhoneBox"),
    errorEl: $("wPhoneError"),
    required: true,
  });

  const sHoursPicker = initHoursPicker($("sHoursPicker"));

  function addDays(isoDate, delta) {
    const [y, m, d] = isoDate.split("-").map(Number);
    const dt = new Date(Date.UTC(y, m - 1, d + delta));
    return dt.toISOString().slice(0, 10);
  }

  function populateDayFilter(todayStr) {
    const hi = getLang() === "hi";
    const sel = $("deskDayFilter");
    const cur = state.selectedDay || todayStr;
    sel.innerHTML = [0, 1, 2, 3]
      .map((delta) => {
        const val = addDays(todayStr, delta);
        const label =
          delta === 0
            ? `${hi ? "आज" : "Today"} (${val})`
            : delta === 1
            ? `${hi ? "कल" : "Tomorrow"} (${val})`
            : val;
        return `<option value="${val}">${esc(label)}</option>`;
      })
      .join("");
    sel.value = cur;
    state.selectedDay = sel.value;
    state.daysInitializedFor = todayStr;
    $("exportCsvLink").href = `${baseApi}/staff/export.csv?day=${encodeURIComponent(state.selectedDay)}`;
  }

  function applyReceptionLang() {
    const hi = getLang() === "hi";
    $("langToggleBtn").textContent = hi ? "English" : "हिन्दी";
    $("patientViewLink").textContent = hi ? "मरीज पेज" : "Patient view";
    $("signOutBtn").textContent = hi ? "लॉगआउट" : "Sign out";
    $("copyClinicLinkBtn").textContent = hi ? "लिंक कॉपी करें" : "Copy patient link";
    $("printPosterLink").textContent = hi ? "QR पोस्टर प्रिंट" : "Print QR Poster";
    $("tvDisplayLink").textContent = hi ? "टीवी स्क्रीन" : "Waiting Room TV";
    $("loginTitle").textContent = hi ? "रिसेप्शन लॉगिन" : "Reception sign in";
    $("loginSub").textContent = hi
      ? "कतार संभालने के लिए अपना 4 अंकों का स्टाफ पिन डालें।"
      : "Enter your clinic Staff PIN to manage the queue.";
    $("lblLoginPin").textContent = hi ? "स्टाफ पिन" : "Staff PIN";
    $("loginSubmitBtn").textContent = hi ? "रिसेप्शन खोलें" : "Unlock reception";
    $("tabBtnDesk").textContent = hi ? "कतार डेस्क" : "Queue Desk";
    $("tabBtnSettings").textContent = hi ? "सेटिंग्स और स्टाफ" : "Settings & Staff";
    $("tabBtnLogs").textContent = hi ? "व्हाट्सएप, SMS और गतिविधि" : "WhatsApp, SMS & Activity";
    $("rNowServingLabel").textContent = hi ? "अभी अंदर हैं" : "NOW SERVING";
    $("curNotifyBtn").textContent = hi ? "संदेश" : "Notify";
    $("curDoneBtn").textContent = hi ? "पूरा हुआ" : "Finish";
    $("curDetailsBtn").textContent = hi ? "नोट / फीस" : "Note / Fee";
    $("curNoShowBtn").textContent = hi ? "नहीं आए" : "No-show";
    $("curCancelBtn").textContent = hi ? "रद्द करें" : "Cancel";
    $("openNewTokenBtn").textContent = hi ? "+ नया टोकन" : "+ New token";
    $("rWaitHeading").textContent = hi ? "प्रतीक्षा सूची" : "Waiting list";
    $("lblMPending").textContent = hi ? "मंजूरी बाकी" : "awaiting review";
    $("lblMWaiting").textContent = hi ? "कतार में" : "waiting in queue";
    $("rReqHeading").textContent = hi ? "बुकिंग अनुरोध" : "Booking requests";
    $("rReqHint").textContent = hi
      ? "कतार में जोड़ने से पहले ऑनलाइन अनुरोध को मंजूर या अस्वीकार करें।"
      : "Approve or decline online patient requests before they enter the waiting list.";
    $("rHistHeading").textContent = hi ? "इतिहास" : "History";
    $("sHeading").textContent = hi ? "क्लिनिक सेटिंग्स" : "Clinic settings";
    $("lblSName").textContent = hi ? "क्लिनिक का नाम" : "Clinic name";
    $("lblSDoctor").textContent = hi ? "डॉक्टर / सेवा" : "Doctor / service";
    $("lblSHours").textContent = hi ? "खुलने का समय" : "Opening hours";
    $("lblSWa").textContent = hi ? "क्लिनिक व्हाट्सएप (वैकल्पिक)" : "Clinic WhatsApp (optional)";
    $("lblSCap").textContent = hi ? "दैनिक मरीज सीमा (1–500)" : "Daily booking capacity (1–500)";
    $("lblSMin").textContent = hi ? "प्रति मरीज अनुमानित मिनट" : "Approx. minutes per patient (1–180)";
    $("lblSTz").textContent = hi ? "टाइमज़ोन" : "Clinic timezone";
    $("lblSOpen").textContent = hi ? "मरीजों की बुकिंग चालू है" : "Accepting patient bookings";
    $("saveSettingsBtn").textContent = hi ? "सेटिंग्स सहेजें" : "Save clinic settings";
    $("holHeading").textContent = hi ? "अवकाश / छुट्टी के दिन" : "Holidays / Doctor leave";
    $("holSub").textContent = hi ? "छुट्टी की तारीख जोड़ने पर उस दिन बुकिंग बंद रहेगी।" : "Block bookings on closed dates or doctor leave days.";
    $("addHolidayBtn").textContent = hi ? "छुट्टी की तारीख जोड़ें" : "Mark clinic closed on date";
    $("repHeading").textContent = hi ? "रिपोर्ट और बैकअप" : "Reports & Backups";
    $("exportCsvLink").textContent = hi ? "CSV डाउनलोड करें" : "Download CSV";
    $("downloadBackupLink").textContent = hi ? "बैकअप डाउनलोड (.sqlite3)" : "Download Clinic Backup (.sqlite3)";
    $("maintHeading").textContent = hi ? "कतार सफाई" : "Queue maintenance";
    $("clearQueueBtn").textContent = hi ? "आज की सक्रिय कतार रद्द करें" : "Clear today's active queue";
    $("secHeading").textContent = hi ? "सुरक्षा और स्टाफ खाते" : "Security & staff accounts";
    $("updatePinBtn").textContent = hi ? "मेरा पिन बदलें" : "Update my PIN";
    $("staffHeading").textContent = hi ? "क्लिनिक स्टाफ" : "Clinic staff accounts";
    $("actLogHeading").textContent = hi ? "क्लिनिक गतिविधि लॉग" : "Clinic activity log";
    $("newTokenTitle").textContent = hi ? "नया टोकन" : "New token";
    $("issueTokenBtn").textContent = hi ? "टोकन जारी करें" : "Issue token";
    $("detailsTitle").textContent = hi ? "विजिट नोट और फीस" : "Visit Note & Fee";
    $("saveDetailsBtn").textContent = hi ? "नोट और फीस सहेजें" : "Save note & fee";
    if (state.daysInitializedFor) populateDayFilter(state.daysInitializedFor);
    if (state.dashboard) renderDashboard(state.dashboard);
  }

  function showSection(name) {
    $("setupSection").classList.toggle("hidden", name !== "setup");
    $("loginSection").classList.toggle("hidden", name !== "login");
    $("workspaceSection").classList.toggle("hidden", name !== "workspace");
    $("signOutBtn").classList.toggle("hidden", name !== "workspace");
  }

  function openNewTokenModal(on) {
    $("newTokenModal").classList.toggle("show", on);
    if (on) {
      $("walkinError").textContent = "";
      $("wShiftField").classList.toggle("hidden", !state.hasTwoShifts);
      $("wName").focus();
    }
  }

  function openDetailsModal(booking) {
    state.editingBookingId = booking ? Number(booking.id) : 0;
    $("detailsModal").classList.toggle("show", Boolean(booking));
    if (booking) {
      $("detailsPatientInfo").textContent = `${formatToken(booking.token)} · ${booking.name} (${booking.reason})`;
      $("dFeeStatus").value = booking.feeStatus || "";
      $("dNote").value = booking.notes || "";
      $("dFeeStatus").focus();
    }
  }

  function formatDeliveryMessage(prefix, waDel, smsDel) {
    const parts = [];
    if (waDel) {
      if (waDel.status === "sent") parts.push("WhatsApp sent");
      else if (waDel.status === "failed") parts.push(`WhatsApp failed: ${waDel.errorDetail || "error"}`);
    }
    if (smsDel && smsDel.status !== "skipped_unconfigured") {
      if (smsDel.status === "sent") parts.push("SMS sent");
      else if (smsDel.status === "failed") parts.push(`SMS failed: ${smsDel.errorDetail || "error"}`);
    }
    return parts.length ? `${prefix} (${parts.join("; ")})` : prefix;
  }

  function buildWhatsAppNotifyHref(clinicName, booking, aheadCount, approxMinutes) {
    const digits = String(booking.phone || "").replace(/\D/g, "");
    let text;
    if (booking.status === "called") {
      text =
        `Hi ${booking.name} 👋 It's your turn now! ` +
        `Token #${booking.token} (${booking.day}) is being called at ${clinicName}. ` +
        `Please proceed to the clinic.`;
    } else if (aheadCount === 0) {
      text =
        `Hi ${booking.name} 👋 Your token is #${booking.token} (${booking.day}).\n` +
        `You are next in line! Please reach ${clinicName} shortly.`;
    } else {
      text =
        `Hi ${booking.name} 👋 Your token is #${booking.token} (${booking.day}).\n` +
        `${aheadCount} patient(s) ahead of you. ` +
        `Please reach ${clinicName} in about ${approxMinutes} minutes (approx.).`;
    }
    return `https://wa.me/${digits}?text=${encodeURIComponent(text)}`;
  }

  async function loadPublicGate() {
    const pub = await apiFetch(`${baseApi}/public/state`);
    updateConnectionBanner($("connBanner"), false);
    const cfg = pub.config;
    const mono = (cfg.name || "Q").replace(/[^A-Za-z0-9]/g, "").slice(0, 1).toUpperCase() || "Q";
    $("rMonogram").textContent = mono;
    $("rClinicTitle").textContent = cfg.name;
    $("rClinicMeta").textContent = cfg.doctor;
    $("rHoursPill").textContent = `🕒 ${cfg.hours}`;
    const openPill = $("rOpenPill");
    openPill.className = cfg.isOpen ? "teal-pill" : "teal-pill paused";
    openPill.innerHTML = `<span class="dot"></span>${cfg.isOpen ? "Open now" : "Bookings paused"}`;
    document.title = `${cfg.name} Reception | QueueCare`;
    if (pub.clinicCode) {
      $("rClinicCodeBadge").textContent = `Code: ${pub.clinicCode}`;
    }
    $("loginUserField").classList.toggle("hidden", Number(pub.staffCount || 1) <= 1);
    if (!pub.configured) {
      state.signedIn = false;
      $("staffSessionBadge").textContent = "Setup required";
      $("rClinicCodeBadge").classList.add("hidden");
      $("copyClinicLinkBtn").classList.add("hidden");
      $("printPosterLink").classList.add("hidden");
      $("tvDisplayLink").classList.add("hidden");
      showSection("setup");
      return;
    }
    await loadDashboard();
  }

  async function loadDashboard() {
    try {
      const qs = new URLSearchParams();
      if (state.selectedDay) qs.set("day", state.selectedDay);
      if ($("deskShiftFilter").value && $("deskShiftFilter").value !== "all") {
        qs.set("shift", $("deskShiftFilter").value);
      }
      const suffix = qs.toString() ? `?${qs.toString()}` : "";
      const data = await apiFetch(`${baseApi}/staff/dashboard${suffix}`);
      updateConnectionBanner($("connBanner"), false);
      state.signedIn = true;
      state.dashboard = data;
      $("staffSessionBadge").textContent = getLang() === "hi" ? "रिसेप्शन चालू" : "Reception active";
      $("staffSessionBadge").className = "pill";
      showSection("workspace");
      renderDashboard(data);
    } catch (err) {
      if (err.status === 401) {
        state.signedIn = false;
        $("staffSessionBadge").textContent = getLang() === "hi" ? "लॉगआउट" : "Signed out";
        $("staffSessionBadge").className = "pill neutral";
        $("rClinicCodeBadge").classList.add("hidden");
        $("copyClinicLinkBtn").classList.add("hidden");
        $("printPosterLink").classList.add("hidden");
        $("tvDisplayLink").classList.add("hidden");
        showSection("login");
        return;
      }
      if (!err.status) {
        updateConnectionBanner($("connBanner"), true);
      } else {
        toast(localizeError(err));
      }
    }
  }

  function findBookingById(id) {
    if (!state.dashboard) return null;
    const d = state.dashboard;
    if (d.current && d.current.id === id) return d.current;
    return [...d.requests, ...d.queue, ...d.history].find((b) => b.id === id) || null;
  }

  function renderDashboard(d) {
    const hi = getLang() === "hi";
    const cfg = d.config;
    const sum = d.summary;
    const mono = (cfg.name || "Q").replace(/[^A-Za-z0-9]/g, "").slice(0, 1).toUpperCase() || "Q";
    state.hasTwoShifts = String(cfg.hours || "").includes("·");
    $("deskShiftFilter").classList.toggle("hidden", !state.hasTwoShifts);
    if (state.daysInitializedFor !== d.today) {
      populateDayFilter(d.today);
    }

    $("rMonogram").textContent = mono;
    $("rClinicTitle").textContent = cfg.name;
    $("rClinicMeta").textContent = cfg.doctor;
    $("rHoursPill").textContent = `🕒 ${cfg.hours}`;
    const openPill = $("rOpenPill");
    openPill.className = cfg.isOpen ? "teal-pill" : "teal-pill paused";
    openPill.innerHTML = `<span class="dot"></span>${cfg.isOpen ? (hi ? "अभी खुला है" : "Open now") : hi ? "बुकिंग बंद है" : "Bookings paused"}`;
    $("rClinicCodeBadge").classList.remove("hidden");
    $("copyClinicLinkBtn").classList.remove("hidden");
    $("printPosterLink").classList.remove("hidden");
    $("tvDisplayLink").classList.remove("hidden");
    $("rClinicCodeBadge").textContent = `${hi ? "कोड" : "Code"}: ${d.clinicCode || d.slug}`;

    $("mPending").textContent = String(sum.pendingCount);
    $("mWaiting").textContent = String(sum.waitingCount);
    $("mCapacity").textContent = `${sum.activeUsed} / ${cfg.capacity}`;
    $("mApproxWait").textContent = sum.waitingCount
      ? `${hi ? "अनुमानित" : "Approx."} ~${sum.approximateWaitMinutes} ${hi ? "मिनट" : "min"}`
      : hi
      ? "कोई इंतजार नहीं"
      : "No wait";
    $("reqCountPill").textContent = `${d.requests.length} ${hi ? "बाकी" : "pending"}`;
    $("rQueuePill").textContent = `${d.queue.length} ${hi ? "कतार में" : "waiting"}`;
    $("historyCountLabel").textContent = `${d.history.length} ${hi ? "बंद" : "closed"}`;

    const isViewingToday = d.selectedDay === d.today;
    const cur = d.current;
    const ring = $("rRingCircle");
    $("nextPatientBtn").disabled = !isViewingToday || (!cur && !d.queue.length);
    if (cur) {
      ring.classList.remove("idle");
      $("rCurrentToken").textContent = String(cur.token);
      $("rCurrentName").textContent = `${cur.name} · ${cur.reason}`;
      $("rCurrentMeta").textContent = `${cur.phone} · ${d.queue.length} ${hi ? "प्रतीक्षा में" : "waiting"}`;
      $("currentActionsRow").classList.remove("hidden");
      $("currentActionsRow").dataset.bookingId = String(cur.id);
      $("curNotifyBtn").href = buildWhatsAppNotifyHref(cfg.name, cur, 0, 0);
      $("nextPatientBtn").textContent = d.queue.length ? (hi ? "अगला ▶" : "Next ▶") : hi ? "पूरा ✓" : "Finish ✓";
    } else {
      ring.classList.add("idle");
      $("rCurrentToken").textContent = "—";
      $("rCurrentName").textContent = d.queue.length
        ? hi
          ? "अगले मरीज के लिए तैयार"
          : "Ready for next patient"
        : hi
        ? "अभी कोई नहीं बुलाया गया"
        : "No patient called";
      $("rCurrentMeta").textContent = `${d.queue.length} ${hi ? "प्रतीक्षा में" : "waiting"}`;
      $("currentActionsRow").classList.add("hidden");
      delete $("currentActionsRow").dataset.bookingId;
      $("nextPatientBtn").textContent = hi ? "अगला ▶" : "Next ▶";
    }

    const qEl = $("confirmedList");
    if (!d.queue.length) {
      qEl.innerHTML = `<div class="empty">${hi ? "प्रतीक्षा सूची में कोई मरीज नहीं है।" : "No confirmed patients waiting."}</div>`;
    } else {
      const minsPer = cfg.minutesPerPatient || 10;
      const offset = cur ? 1 : 0;
      qEl.innerHTML = d.queue
        .map((q, idx) => {
          const ahead = idx + offset;
          const approxMin = ahead * minsPer;
          const waHref = buildWhatsAppNotifyHref(cfg.name, q, ahead, approxMin);
          const sBadge = q.shift && q.shift !== "all" ? ` · ${q.shift}` : "";
          return (
            `<div class="person">` +
            `<span class="num">${esc(String(q.token))}</span>` +
            `<span class="pinfo"><strong>${esc(q.name)}</strong>` +
            `<small>${ahead} ${hi ? "आगे" : "ahead"} · ~${approxMin} ${hi ? "मिनट (अनुमानित)" : "min (approx.)"}${esc(sBadge)} · ${esc(q.phone)}</small></span>` +
            `<div class="person-actions">` +
            `<a class="btn wa sm" href="${esc(waHref)}" target="_blank" rel="noopener">${hi ? "संदेश" : "Notify"}</a>` +
            `<button class="btn soft sm" type="button" data-act="call" data-id="${q.id}" ${cur || !isViewingToday ? "disabled" : ""}>${hi ? "बुलाएं" : "Call"}</button>` +
            `<button class="btn danger sm" type="button" data-act="cancel" data-id="${q.id}">${hi ? "रद्द" : "Cancel"}</button>` +
            `</div>` +
            `</div>`
          );
        })
        .join("");
    }

    const reqEl = $("requestsList");
    if (!d.requests.length) {
      reqEl.innerHTML = `<div class="empty">${hi ? "कोई नया बुकिंग अनुरोध नहीं है।" : "No pending booking requests."}</div>`;
    } else {
      reqEl.innerHTML = d.requests
        .map(
          (r) =>
            `<div class="person">` +
            `<span class="num">${esc(formatToken(r.token))}</span>` +
            `<span class="pinfo"><strong>${esc(r.name)}</strong><small>${esc(r.reason)}${r.shift && r.shift !== "all" ? " · " + esc(r.shift) : ""} · ${esc(r.phone)} · ${esc(formatTime(r.createdAt))}</small></span>` +
            `<div class="person-actions">` +
            `<button class="btn danger sm" type="button" data-act="reject" data-id="${r.id}">${hi ? "अस्वीकार" : "Decline"}</button>` +
            `<button class="btn primary sm" type="button" data-act="confirm" data-id="${r.id}">${hi ? "मंजूर करें" : "Confirm"}</button>` +
            `</div>` +
            `</div>`
        )
        .join("");
    }

    const hEl = $("historyList");
    if (!d.history.length) {
      hEl.innerHTML = `<div class="empty">${hi ? "अभी कोई पूर्ण या बंद बुकिंग नहीं है।" : "No completed or closed bookings yet."}</div>`;
    } else {
      hEl.innerHTML = d.history
        .slice(0, 15)
        .map((h) => {
          const st = statusInfo(h.status);
          const feeTag = h.feeStatus ? ` · fee: ${h.feeStatus}` : "";
          return (
            `<div class="person">` +
            `<span class="num">${esc(formatToken(h.token))}</span>` +
            `<span class="pinfo"><strong>${esc(h.name)}</strong><small>${esc(h.reason)}${esc(feeTag)}${h.notes ? " · " + esc(h.notes) : ""}</small></span>` +
            `<div class="person-actions">` +
            `<button class="btn ghost sm" type="button" data-edit-details="${h.id}">${hi ? "नोट" : "Note"}</button>` +
            `<span class="pill ${esc(st.pill)}">${esc(hi ? st.hiLabel : st.label)}</span>` +
            `</div>` +
            `</div>`
          );
        })
        .join("");
    }

    if (!state.settingsPopulated) {
      $("sName").value = cfg.name;
      $("sDoctor").value = cfg.doctor;
      if (sHoursPicker) sHoursPicker.setValue(cfg.hours);
      $("sWhatsapp").value = cfg.whatsapp ? cfg.whatsapp.replace(/^\+91/, "") : "";
      $("sCapacity").value = String(cfg.capacity);
      $("sMinutes").value = String(cfg.minutesPerPatient);
      $("sTimezone").value = cfg.timezone;
      $("sIsOpen").checked = Boolean(cfg.isOpen);
      $("hDay").min = d.today;
      if (!$("hDay").value) $("hDay").value = d.today;
      state.settingsPopulated = true;
    }

    $("holidaysList").innerHTML = d.holidays.length
      ? d.holidays
          .map(
            (h) =>
              `<div class="person">` +
              `<span class="pinfo"><strong>${esc(h.day)}</strong><small>${esc(h.reason)}</small></span>` +
              `<button class="btn danger sm" type="button" data-remove-holiday="${esc(h.day)}">${hi ? "हटाएं" : "Remove"}</button>` +
              `</div>`
          )
          .join("")
      : `<div class="empty">${hi ? "कोई छुट्टी की तारीख तय नहीं है।" : "No holidays scheduled."}</div>`;

    $("staffAccountsList").innerHTML = d.staffAccounts
      .map(
        (s) =>
          `<div class="person">` +
          `<span class="pinfo"><strong>${esc(s.displayName)} (${esc(s.username)})</strong>` +
          `<small>Role: ${esc(s.role)} · Last login: ${esc(formatTime(s.lastLoginAt))}</small></span>` +
          `<span class="pill ${s.active ? "" : "red"}">${s.active ? "Active" : "Inactive"}</span>` +
          `</div>`
      )
      .join("");
    $("addStaffForm").classList.remove("hidden");

    const wa = d.whatsapp;
    const waPill = $("waConfigPill");
    if (wa.configured) {
      waPill.className = "pill";
      waPill.textContent = "Configured";
      $("waConfigDetail").textContent =
        `Meta Graph ${wa.graphVersion} (${wa.templateLanguage}) · Templates: ` +
        `${wa.templates.confirmed}, ${wa.templates.called}, ${wa.templates.cancelled}`;
    } else {
      waPill.className = "pill";
      waPill.textContent = "1-Click WhatsApp";
      $("waConfigDetail").textContent =
        "1-Click WhatsApp is active: tap the green Notify button beside the active or waiting patient to open a pre-filled WhatsApp message from this device at ₹0 cost. (Optional: set WHATSAPP_TOKEN and WHATSAPP_PHONE_NUMBER_ID for automated Cloud API.)";
    }

    const sms = d.sms || { configured: false, provider: "unconfigured" };
    const smsPill = $("smsConfigPill");
    if (sms.configured) {
      smsPill.className = "pill";
      smsPill.textContent = `Configured (${sms.provider})`;
      $("smsConfigDetail").textContent = `Sender ID: ${sms.senderId || "default"}`;
    } else {
      smsPill.className = "pill neutral";
      smsPill.textContent = "Not configured";
      $("smsConfigDetail").textContent =
        "Set SMS_WEBHOOK_URL and SMS_API_KEY to enable automated SMS fallback for keypad phones.";
    }

    $("waLogsBody").innerHTML = d.notifications.length
      ? d.notifications
          .map(
            (n) =>
              `<tr>` +
              `<td>${esc(formatTime(n.at))}</td>` +
              `<td>${esc(n.channel)} / ${esc(n.eventType)}</td>` +
              `<td>${esc(n.recipientPhone)}</td>` +
              `<td><strong>${esc(n.status)}</strong>${n.errorDetail ? `<br><span class="xs muted">${esc(n.errorDetail)}</span>` : ""}</td>` +
              `</tr>`
          )
          .join("")
      : '<tr><td colspan="4" class="muted">No notification events logged yet.</td></tr>';

    $("auditLogsBody").innerHTML = d.auditLog.length
      ? d.auditLog
          .map(
            (a) =>
              `<tr>` +
              `<td>${esc(formatTime(a.at))}</td>` +
              `<td>${esc(a.actorName || a.actorType)}</td>` +
              `<td><code>${esc(a.action)}</code></td>` +
              `<td>${esc(a.detail)}</td>` +
              `</tr>`
          )
          .join("")
      : '<tr><td colspan="4" class="muted">No activity yet.</td></tr>';
  }

  async function runBookingAction(bookingId, action) {
    try {
      const res = await apiFetch(`${baseApi}/staff/bookings/${bookingId}/action`, {
        method: "POST",
        body: { action },
      });
      const labels = {
        confirm: "Booking confirmed.",
        reject: "Booking declined.",
        call: "Patient called.",
        done: "Consultation finished.",
        no_show: "Marked as no-show.",
        cancel: "Booking cancelled.",
      };
      toast(formatDeliveryMessage(labels[action] || "Updated.", res.whatsappDelivery, res.smsDelivery));
      await loadDashboard();
    } catch (err) {
      toast(localizeError(err));
    }
  }

  $("langToggleBtn").addEventListener("click", () => {
    setLang(getLang() === "hi" ? "en" : "hi");
    applyReceptionLang();
  });

  $("deskDayFilter").addEventListener("change", () => {
    state.selectedDay = $("deskDayFilter").value;
    $("exportCsvLink").href = `${baseApi}/staff/export.csv?day=${encodeURIComponent(state.selectedDay)}`;
    loadDashboard();
  });

  $("deskShiftFilter").addEventListener("change", () => {
    loadDashboard();
  });

  $("tab-desk").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-act]");
    if (btn) {
      runBookingAction(Number(btn.dataset.id), btn.dataset.act);
      return;
    }
    const editBtn = e.target.closest("button[data-edit-details]");
    if (editBtn) {
      const bk = findBookingById(Number(editBtn.dataset.editDetails));
      if (bk) openDetailsModal(bk);
      return;
    }
    const curBtn = e.target.closest("button[data-cur-act]");
    if (curBtn) {
      const bid = Number($("currentActionsRow").dataset.bookingId || "0");
      if (bid) runBookingAction(bid, curBtn.dataset.curAct);
    }
  });

  $("curDetailsBtn").addEventListener("click", () => {
    if (state.dashboard && state.dashboard.current) {
      openDetailsModal(state.dashboard.current);
    }
  });

  $("nextPatientBtn").addEventListener("click", async () => {
    try {
      const res = await apiFetch(`${baseApi}/staff/queue/advance`, {
        method: "POST",
        body: {},
      });
      if (res.called) {
        toast(
          formatDeliveryMessage(
            `Now serving #${res.called.token} (${res.called.name}).`,
            res.whatsappDelivery,
            res.smsDelivery
          )
        );
      } else if (res.finished) {
        toast(`Finished #${res.finished.token} (${res.finished.name}). Queue is clear.`);
      }
      await loadDashboard();
    } catch (err) {
      toast(localizeError(err));
    }
  });

  $("openNewTokenBtn").addEventListener("click", () => openNewTokenModal(true));
  $("closeNewTokenBtn").addEventListener("click", () => openNewTokenModal(false));
  $("newTokenModal").addEventListener("click", (e) => {
    if (e.target === $("newTokenModal")) openNewTokenModal(false);
  });

  $("closeDetailsBtn").addEventListener("click", () => openDetailsModal(null));
  $("detailsModal").addEventListener("click", (e) => {
    if (e.target === $("detailsModal")) openDetailsModal(null);
  });

  $("detailsForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.editingBookingId) return;
    try {
      await apiFetch(`${baseApi}/staff/bookings/${state.editingBookingId}/details`, {
        method: "POST",
        body: {
          feeStatus: $("dFeeStatus").value,
          note: $("dNote").value.trim(),
        },
      });
      openDetailsModal(null);
      toast("Visit note & fee updated.");
      await loadDashboard();
    } catch (err) {
      toast(localizeError(err));
    }
  });

  document.querySelectorAll(".tabs button[data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.activeTab = btn.dataset.tab;
      document.querySelectorAll(".tabs button[data-tab]").forEach((b) => {
        b.classList.toggle("active", b === btn);
      });
      ["desk", "settings", "logs"].forEach((t) => {
        $("tab-" + t).classList.toggle("hidden", t !== state.activeTab);
      });
    });
  });

  $("setupForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = $("setupError");
    errEl.textContent = "";
    const pin = $("setupPin").value;
    if (pin !== $("setupPinConfirm").value) {
      errEl.textContent = "PIN entries do not match.";
      return;
    }
    try {
      await apiFetch(`${baseApi}/staff/setup`, {
        method: "POST",
        body: {
          username: $("setupUser").value.trim().toLowerCase(),
          displayName: $("setupDisplay").value.trim(),
          pin,
        },
      });
      $("setupForm").reset();
      toast("Staff account configured.");
      await loadDashboard();
    } catch (err) {
      errEl.textContent = localizeError(err);
    }
  });

  $("loginForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = $("loginError");
    errEl.textContent = "";
    try {
      await apiFetch(`${baseApi}/staff/login`, {
        method: "POST",
        body: {
          username: $("loginUser").value.trim().toLowerCase(),
          pin: $("loginPin").value,
        },
      });
      $("loginPin").value = "";
      toast(getLang() === "hi" ? "रिसेप्शन खुल गया।" : "Reception unlocked.");
      await loadDashboard();
    } catch (err) {
      errEl.textContent = localizeError(err);
    }
  });

  $("copyClinicLinkBtn").addEventListener("click", async () => {
    const link = `${location.origin}/c/${encodeURIComponent(slug)}`;
    try {
      await navigator.clipboard.writeText(link);
      toast("Patient booking link copied: " + link);
    } catch {
      toast(link);
    }
  });

  $("walkinForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = $("walkinError");
    errEl.textContent = "";
    if (!validateWalkinPhone()) {
      errEl.textContent = localizeError({
        errorCode: "ERR_INVALID_PHONE",
        message: "Enter a valid 10-digit Indian mobile number starting with 6–9.",
      });
      return;
    }
    try {
      const res = await apiFetch(`${baseApi}/staff/bookings`, {
        method: "POST",
        body: {
          name: $("wName").value.trim(),
          phone: wPhoneInput.value.trim(),
          reason: $("wReason").value,
          shift: state.hasTwoShifts ? $("wShift").value : "all",
          day: state.selectedDay || undefined,
          confirm: $("wAutoConfirm").checked,
        },
      });
      $("walkinForm").reset();
      $("wAutoConfirm").checked = true;
      openNewTokenModal(false);
      toast(
        formatDeliveryMessage(
          `Issued token #${res.token} (${res.name}).`,
          res.whatsappDelivery,
          res.smsDelivery
        )
      );
      await loadDashboard();
    } catch (err) {
      errEl.textContent = localizeError(err);
    }
  });

  $("holidayForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiFetch(`${baseApi}/staff/holidays`, {
        method: "POST",
        body: {
          action: "add",
          day: $("hDay").value,
          reason: $("hReason").value.trim() || "Clinic closed",
        },
      });
      $("hReason").value = "";
      toast("Holiday saved.");
      await loadDashboard();
    } catch (err) {
      toast(localizeError(err));
    }
  });

  $("holidaysList").addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-remove-holiday]");
    if (!btn) return;
    try {
      await apiFetch(`${baseApi}/staff/holidays`, {
        method: "POST",
        body: { action: "remove", day: btn.dataset.removeHoliday },
      });
      toast("Holiday removed.");
      await loadDashboard();
    } catch (err) {
      toast(localizeError(err));
    }
  });

  $("signOutBtn").addEventListener("click", async () => {
    try {
      await apiFetch(`${baseApi}/staff/logout`, {
        method: "POST",
        body: {},
      });
    } catch {
      /* ignore */
    }
    state.signedIn = false;
    state.settingsPopulated = false;
    toast("Signed out.");
    await loadPublicGate();
  });

  $("settingsForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = $("settingsError");
    errEl.textContent = "";
    if (!validateSettingsWa()) {
      errEl.textContent = "Check the clinic WhatsApp mobile number.";
      return;
    }
    const hoursVal = sHoursPicker ? sHoursPicker.getValue() : "";
    if (!hoursVal) {
      errEl.textContent = "Check the clinic opening and closing times.";
      return;
    }
    try {
      await apiFetch(`${baseApi}/staff/settings`, {
        method: "POST",
        body: {
          name: $("sName").value.trim(),
          doctor: $("sDoctor").value.trim(),
          hours: hoursVal,
          whatsapp: sWaInput.value.trim(),
          capacity: Number($("sCapacity").value),
          minutesPerPatient: Number($("sMinutes").value),
          timezone: $("sTimezone").value.trim(),
          isOpen: $("sIsOpen").checked,
        },
      });
      state.settingsPopulated = false;
      toast("Clinic settings saved.");
      await loadDashboard();
    } catch (err) {
      errEl.textContent = localizeError(err);
    }
  });

  $("clearQueueBtn").addEventListener("click", async () => {
    if (!confirm("Cancel all active requests, waiting patients, and current call for today?")) {
      return;
    }
    try {
      const res = await apiFetch(`${baseApi}/staff/queue/clear`, {
        method: "POST",
        body: {},
      });
      toast(`Cleared ${res.clearedCount} active booking(s).`);
      await loadDashboard();
    } catch (err) {
      toast(localizeError(err));
    }
  });

  $("changePinForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = $("pinError");
    errEl.textContent = "";
    try {
      await apiFetch(`${baseApi}/staff/change-pin`, {
        method: "POST",
        body: {
          currentPin: $("curPin").value,
          newPin: $("newPin").value,
        },
      });
      $("changePinForm").reset();
      toast("Staff PIN updated. Other sessions signed out.");
      await loadDashboard();
    } catch (err) {
      errEl.textContent = localizeError(err);
    }
  });

  $("addStaffForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = $("addStaffError");
    errEl.textContent = "";
    try {
      await apiFetch(`${baseApi}/staff/accounts`, {
        method: "POST",
        body: {
          username: $("addStaffUser").value.trim().toLowerCase(),
          displayName: $("addStaffDisplay").value.trim(),
          pin: $("addStaffPin").value,
          role: $("addStaffRole").value,
        },
      });
      $("addStaffForm").reset();
      toast("Staff account created.");
      await loadDashboard();
    } catch (err) {
      errEl.textContent = localizeError(err);
    }
  });

  applyReceptionLang();
  loadPublicGate().catch((err) => {
    if (!err.status) updateConnectionBanner($("connBanner"), true);
    else toast(localizeError(err));
  });
  const sse = subscribeClinicEvents(slug, () => {
    if (state.signedIn) loadDashboard();
  });
  setInterval(() => {
    if (!document.hidden && state.signedIn && !sse.isOpen()) {
      loadDashboard();
    }
  }, 10000);
})();
