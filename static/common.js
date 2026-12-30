/* Shared frontend helpers for QueueCare */
(function () {
  "use strict";

  const STATUS_META = {
    requested: { label: "Waiting for clinic approval", hiLabel: "अस्पताल की मंजूरी बाकी है", pill: "amber" },
    confirmed: { label: "Confirmed in queue", hiLabel: "नंबर पक्का हो गया", pill: "mint" },
    called: { label: "Your turn now", hiLabel: "आपकी बारी आ गई है", pill: "blue" },
    done: { label: "Completed", hiLabel: "जांच पूरी हो गई", pill: "neutral" },
    no_show: { label: "Missed turn (No-show)", hiLabel: "बारी छूट गई", pill: "red" },
    cancelled: { label: "Cancelled", hiLabel: "रद्द हो गया", pill: "red" },
    rejected: { label: "Declined", hiLabel: "अस्वीकृत", pill: "red" },
  };

  const HI_ERROR_MAP = {
    ERR_INVALID_PHONE: "6–9 से शुरू होने वाला सही 10 अंकों का मोबाइल नंबर लिखें।",
    ERR_DUPLICATE_BOOKING: "इस मोबाइल नंबर से आज पहले ही एक बुकिंग मौजूद है।",
    ERR_CAPACITY_FULL: "आज के सभी टोकन पूरे हो चुके हैं। कृपया क्लिनिक से संपर्क करें।",
    ERR_CLINIC_PAUSED: "अभी क्लिनिक ने ऑनलाइन बुकिंग रोकी हुई है।",
    ERR_INVALID_PIN: "कृपया सही 4 अंकों का स्टाफ पिन डालें।",
    ERR_WEAK_PIN: "मजबूत 4 अंकों का पिन चुनें (जैसे 1234 या 0000 न रखें)।",
    ERR_RATE_LIMITED: "बहुत ज़्यादा प्रयास हुए हैं। कृपया कुछ मिनट बाद कोशिश करें।",
    ERR_CLINIC_NOT_FOUND: "इस कोड या लिंक से कोई क्लिनिक नहीं मिला।",
    ERR_CLINIC_HOLIDAY: "इस तारीख को क्लिनिक बंद है। कृपया दूसरी तारीख चुनें।",
    ERR_DATE_OUT_OF_RANGE: "बुकिंग केवल आज से अगले 3 दिनों तक के लिए खुली है।",
    ERR_WRONG_DAY: "केवल आज की बुकिंग को ही बुलाया या पूरा किया जा सकता है।",
    ERR_LOOKUP_EMPTY: "कृपया क्लिनिक कोड या नाम लिखें।",
    ERR_AUTH: "स्टाफ पिन सही नहीं है।",
    ERR_AUTH_REQUIRED: "कृपया रिसेप्शन में दोबारा लॉगिन करें।",
    ERR_INVITE_REQUIRED: "क्लिनिक बनाने के लिए सही इनवाइट कोड डालें।",
    ERR_INVALID_TEXT: "कृपया सही जानकारी भरें।",
  };

  function getLang() {
    try {
      return localStorage.getItem("qc_lang") === "hi" ? "hi" : "en";
    } catch {
      return "en";
    }
  }

  function setLang(lang) {
    try {
      localStorage.setItem("qc_lang", lang === "hi" ? "hi" : "en");
    } catch {
      /* ignore */
    }
  }

  function localizeError(err) {
    if (getLang() === "hi" && err && err.errorCode && HI_ERROR_MAP[err.errorCode]) {
      return HI_ERROR_MAP[err.errorCode];
    }
    return (err && err.message) || "Request failed.";
  }

  function speakText(text, lang) {
    try {
      if (!("speechSynthesis" in window)) return false;
      window.speechSynthesis.cancel();
      const utter = new SpeechSynthesisUtterance(text);
      utter.lang = lang === "hi" ? "hi-IN" : "en-IN";
      utter.rate = 0.92;
      window.speechSynthesis.speak(utter);
      return true;
    } catch {
      return false;
    }
  }

  let toastTimer = null;

  function $(id) {
    return document.getElementById(id);
  }

  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (ch) => {
      switch (ch) {
        case "&":
          return "&amp;";
        case "<":
          return "&lt;";
        case ">":
          return "&gt;";
        case '"':
          return "&quot;";
        case "'":
          return "&#39;";
        default:
          return ch;
      }
    });
  }

  function formatToken(token) {
    return "#" + String(token ?? 0).padStart(2, "0");
  }

  function formatTime(epochSeconds) {
    if (!epochSeconds) return "—";
    try {
      return new Date(epochSeconds * 1000).toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
      });
    } catch {
      return "—";
    }
  }

  function statusInfo(status) {
    return STATUS_META[status] || { label: status, hiLabel: status, pill: "neutral" };
  }

  function toast(message) {
    const el = $("toast");
    if (!el) return;
    el.textContent = message;
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 3600);
  }

  function clinicSlugFromLocation() {
    const match = location.pathname.match(/^\/c\/([a-z0-9-]+)/);
    if (match) return match[1];
    const fromQuery = new URLSearchParams(location.search).get("clinic");
    return fromQuery || "greenfield";
  }

  function updateConnectionBanner(bannerEl, isOffline) {
    if (!bannerEl) return;
    const hi = getLang() === "hi";
    bannerEl.classList.toggle("hidden", !isOffline);
    if (isOffline) {
      bannerEl.textContent = hi
        ? "इंटरनेट कनेक्शन धीमा या बंद है — पिछला डेटा दिख रहा है, दोबारा जुड़ रहे हैं..."
        : "Connection lost — showing last known update. Reconnecting...";
    }
  }

  async function apiFetch(url, { method = "GET", body = undefined } = {}) {
    const headers = {
      "X-Requested-With": "QueueCare",
    };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
    }
    const resp = await fetch(url, {
      method,
      credentials: "same-origin",
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
    let payload;
    try {
      payload = await resp.json();
    } catch {
      payload = { error: "Unexpected response from server.", errorCode: "ERR_BAD_JSON" };
    }
    if (!resp.ok) {
      const err = new Error(payload.error || `Request failed (${resp.status})`);
      err.status = resp.status;
      err.errorCode = payload.errorCode || "";
      err.payload = payload;
      err.localizedMessage = localizeError(err);
      throw err;
    }
    return payload;
  }

  function validateIndianMobileDigits(raw) {
    const cleaned = String(raw || "").replace(/[\s-]+/g, "").replace(/^\+91/, "");
    return /^[6-9]\d{9}$/.test(cleaned) ? cleaned : null;
  }

  function attachIndianMobileInput(inputEl, { boxEl = null, errorEl = null, required = true } = {}) {
    if (!inputEl) return () => null;

    function normalizeAndValidate(showEmptyError) {
      let digits = inputEl.value.replace(/\D/g, "");
      if (digits.length === 12 && digits.startsWith("91")) {
        digits = digits.slice(2);
      }
      if (digits.length > 10) {
        digits = digits.slice(0, 10);
      }
      if (inputEl.value !== digits) {
        inputEl.value = digits;
      }

      const hi = getLang() === "hi";
      let message = "";
      if (!digits) {
        if (showEmptyError && required) {
          message = hi
            ? "10 अंकों का मोबाइल नंबर लिखें।"
            : "Enter a 10-digit Indian mobile number.";
        }
      } else if (!/^[6-9]/.test(digits)) {
        message = hi
          ? "मोबाइल नंबर 6, 7, 8 या 9 से शुरू होना चाहिए।"
          : "Indian mobile numbers must start with 6, 7, 8, or 9.";
      } else if (digits.length < 10) {
        message = hi
          ? `पूरे 10 अंक लिखें (${digits.length}/10)।`
          : "Enter all 10 digits (" + digits.length + "/10).";
      }

      if (boxEl) boxEl.classList.toggle("invalid", Boolean(message));
      inputEl.setAttribute("aria-invalid", message ? "true" : "false");
      if (errorEl) errorEl.textContent = message;
      return !message && (!required || digits.length === 10);
    }

    inputEl.addEventListener("paste", (e) => {
      const pasted = (e.clipboardData && e.clipboardData.getData("text")) || "";
      if (!pasted) return;
      e.preventDefault();
      let digits = pasted.replace(/\D/g, "");
      if (digits.length === 12 && digits.startsWith("91")) {
        digits = digits.slice(2);
      }
      inputEl.value = digits.slice(0, 10);
      normalizeAndValidate(true);
    });

    inputEl.addEventListener("input", () => normalizeAndValidate(false));
    inputEl.addEventListener("blur", () => normalizeAndValidate(Boolean(inputEl.value)));

    return () => normalizeAndValidate(true);
  }

  function formatMinutes12h(totalMinutes) {
    const h24 = Math.floor(totalMinutes / 60);
    const m = totalMinutes % 60;
    const period = h24 >= 12 ? "PM" : "AM";
    const h12 = h24 % 12 === 0 ? 12 : h24 % 12;
    return `${h12}:${String(m).padStart(2, "0")} ${period}`;
  }

  function parseTimeToMinutes(raw) {
    const m = String(raw || "").trim().match(/^(\d{1,2})(?::(\d{2}))?\s*(am|pm)$/i);
    if (!m) return null;
    let h = parseInt(m[1], 10);
    const min = m[2] ? parseInt(m[2], 10) : 0;
    const ap = m[3].toUpperCase();
    if (h < 1 || h > 12 || min < 0 || min > 59) return null;
    if (ap === "AM" && h === 12) h = 0;
    if (ap === "PM" && h !== 12) h += 12;
    return h * 60 + min;
  }

  function initHoursPicker(containerEl) {
    if (!containerEl) return null;
    const optionsHtml = [];
    for (let mins = 360; mins <= 1380; mins += 30) {
      const label = formatMinutes12h(mins);
      optionsHtml.push(`<option value="${mins}">${label}</option>`);
    }
    const opts = optionsHtml.join("");

    containerEl.classList.add("hours-picker");
    containerEl.innerHTML =
      `<div class="hours-row">` +
      `<select class="h-start1" aria-label="Opening time">${opts}</select>` +
      `<span>to</span>` +
      `<select class="h-end1" aria-label="Closing time">${opts}</select>` +
      `</div>` +
      `<label class="checkbox-row xs" style="font-size:13px;">` +
      `<input type="checkbox" class="h-slot2-toggle">` +
      `<span>Add evening / second slot</span>` +
      `</label>` +
      `<div class="hours-row h-slot2-row hidden">` +
      `<select class="h-start2" aria-label="Evening opening time">${opts}</select>` +
      `<span>to</span>` +
      `<select class="h-end2" aria-label="Evening closing time">${opts}</select>` +
      `</div>` +
      `<div class="xs muted h-preview"></div>` +
      `<div class="field-error h-error"></div>`;

    const s1 = containerEl.querySelector(".h-start1");
    const e1 = containerEl.querySelector(".h-end1");
    const toggle2 = containerEl.querySelector(".h-slot2-toggle");
    const row2 = containerEl.querySelector(".h-slot2-row");
    const s2 = containerEl.querySelector(".h-start2");
    const e2 = containerEl.querySelector(".h-end2");
    const preview = containerEl.querySelector(".h-preview");
    const errEl = containerEl.querySelector(".h-error");

    s1.value = "540";
    e1.value = "780";
    s2.value = "1020";
    e2.value = "1200";

    function buildSummary() {
      const slot1 = `${formatMinutes12h(Number(s1.value))} – ${formatMinutes12h(Number(e1.value))}`;
      if (!toggle2.checked) return slot1;
      const slot2 = `${formatMinutes12h(Number(s2.value))} – ${formatMinutes12h(Number(e2.value))}`;
      return `${slot1} · ${slot2}`;
    }

    function validate() {
      errEl.textContent = "";
      if (Number(e1.value) <= Number(s1.value)) {
        errEl.textContent = "Closing time must be after opening time.";
        return null;
      }
      if (toggle2.checked && Number(e2.value) <= Number(s2.value)) {
        errEl.textContent = "Evening closing time must be after evening opening time.";
        return null;
      }
      const text = buildSummary();
      preview.textContent = "Preview: " + text;
      return text;
    }

    function sync() {
      row2.classList.toggle("hidden", !toggle2.checked);
      preview.textContent = "Preview: " + buildSummary();
      errEl.textContent = "";
    }

    [s1, e1, s2, e2].forEach((sel) => sel.addEventListener("change", validate));
    toggle2.addEventListener("change", () => {
      sync();
      validate();
    });

    function setValue(hoursStr) {
      const parts = String(hoursStr || "").split("·").map((p) => p.trim()).filter(Boolean);
      const rangeRegex = /^(.+?)\s*[–-]\s*(.+)$/;
      if (parts[0]) {
        const m1 = parts[0].match(rangeRegex);
        if (m1) {
          const a = parseTimeToMinutes(m1[1]);
          const b = parseTimeToMinutes(m1[2]);
          if (a !== null && s1.querySelector(`option[value="${a}"]`)) s1.value = String(a);
          if (b !== null && e1.querySelector(`option[value="${b}"]`)) e1.value = String(b);
        }
      }
      if (parts[1]) {
        const m2 = parts[1].match(rangeRegex);
        if (m2) {
          const a2 = parseTimeToMinutes(m2[1]);
          const b2 = parseTimeToMinutes(m2[2]);
          toggle2.checked = true;
          if (a2 !== null && s2.querySelector(`option[value="${a2}"]`)) s2.value = String(a2);
          if (b2 !== null && e2.querySelector(`option[value="${b2}"]`)) e2.value = String(b2);
        }
      } else {
        toggle2.checked = false;
      }
      sync();
    }

    sync();
    return {
      getValue: () => validate(),
      setValue,
    };
  }

  function registerServiceWorker() {
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }
  }

  function subscribeClinicEvents(slug, onUpdate) {
    if (!("EventSource" in window) || !slug) {
      return { close: () => {}, isOpen: () => false };
    }
    let es = null;
    let open = false;
    try {
      es = new EventSource(`/c/${encodeURIComponent(slug)}/api/events`);
      es.addEventListener("ready", () => {
        open = true;
      });
      es.addEventListener("update", () => {
        if (!document.hidden) onUpdate();
      });
      es.onerror = () => {
        open = false;
        if (typeof EventSource !== "undefined" && es.readyState === EventSource.CLOSED) {
          es.close();
        }
      };
    } catch {
      open = false;
    }
    return {
      close: () => {
        if (es) es.close();
      },
      isOpen: () => open,
    };
  }

  registerServiceWorker();

  window.QC = {
    $,
    esc,
    formatToken,
    formatTime,
    statusInfo,
    getLang,
    setLang,
    localizeError,
    speakText,
    toast,
    clinicSlugFromLocation,
    updateConnectionBanner,
    subscribeClinicEvents,
    apiFetch,
    validateIndianMobileDigits,
    attachIndianMobileInput,
    initHoursPicker,
  };
})();
