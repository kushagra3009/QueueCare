/* Portal & Create-Clinic scripts */
(function () {
  "use strict";
  const {
    $,
    esc,
    apiFetch,
    attachIndianMobileInput,
    initHoursPicker,
    getLang,
    setLang,
    localizeError,
    toast,
  } = window.QC;

  // Landing portal logic
  const lookupForm = $("lookupForm");
  if (lookupForm) {
    const slugInput = $("lookupSlug");
    const lookupMsg = $("lookupMsg");
    const defaultCard = $("defaultClinicCard");
    const openReceptionBtn = $("openReceptionBtn");
    const langBtn = $("langToggleBtn");
    let defaultClinicData = null;

    function applyPortalLang() {
      const hi = getLang() === "hi";
      if (langBtn) langBtn.textContent = hi ? "English" : "हिन्दी";
      $("navNewClinicBtn").textContent = hi ? "नया क्लिनिक जोड़ें" : "Register clinic";
      $("pKicker").textContent = hi ? "कम इंतजार, बेहतर इलाज।" : "More care. Less waiting.";
      $("pHeading").textContent = hi ? "बिना भीड़ के डॉक्टर से मिलें।" : "Care without the wait.";
      $("pSub").textContent = hi
        ? "घर बैठे टोकन लें, मोबाइल पर अपनी बारी देखें और क्लिनिक में बेवजह इंतजार से बचें।"
        : "Request your clinic token from home, see live queue updates on your phone, and avoid crowded waiting rooms.";
      $("findTitle").textContent = hi ? "अपना क्लिनिक खोलें" : "Open your clinic";
      $("findHint").innerHTML = hi
        ? "डॉक्टर या रिसेप्शन से मिला <strong>क्लिनिक कोड</strong> डालें (जैसे <strong>1001</strong>)।"
        : "Enter the Clinic Code given by your doctor or reception (for example <strong>1001</strong>).";
      $("lookupLabel").textContent = hi ? "क्लिनिक कोड या नाम" : "Clinic Code or Link Name";
      $("openPatientBtn").textContent = hi ? "टोकन बुक करें" : "Book token";
      $("openReceptionBtn").textContent = hi ? "रिसेप्शन लॉगिन" : "Reception login";
      $("createCardTitle").textContent = hi ? "क्लिनिक संचालकों के लिए" : "For clinic owners";
      $("createCardSub").textContent = hi
        ? "1 मिनट में अपने क्लिनिक की डिजिटल कतार शुरू करें। आपको अपना क्लिनिक कोड और रिसेप्शन डेस्क मिलेगा।"
        : "Start a digital queue for your clinic in 1 minute. You get your own clinic code, patient booking link, and reception desk.";
      $("createClinicCta").textContent = hi ? "नया क्लिनिक बनाएं →" : "Set up a new clinic →";
      renderDefaultCard();
    }

    function renderDefaultCard() {
      if (!defaultClinicData) return;
      const hi = getLang() === "hi";
      const c = defaultClinicData;
      defaultCard.classList.remove("hidden");
      defaultCard.innerHTML =
        `<strong>${esc(c.name)}</strong><br>` +
        `<span class="xs">${hi ? "क्लिनिक कोड" : "Clinic Code"}: <code>${esc(c.clinicCode || c.slug)}</code></span>` +
        `<div class="actions-row">` +
        `<a class="btn primary sm" href="${esc(c.url)}">${hi ? "टोकन बुक करें" : "Book token"}</a>` +
        `<a class="btn soft sm" href="${esc(c.receptionUrl)}">${hi ? "रिसेप्शन" : "Reception"}</a>` +
        `</div>`;
    }

    if (langBtn) {
      langBtn.addEventListener("click", () => {
        setLang(getLang() === "hi" ? "en" : "hi");
        applyPortalLang();
      });
    }

    async function resolveClinic(targetMode) {
      lookupMsg.textContent = "";
      const raw = slugInput.value.trim();
      if (!raw) {
        lookupMsg.textContent =
          getLang() === "hi" ? "कृपया क्लिनिक कोड डालें।" : "Enter a Clinic Code or link name.";
        return;
      }
      try {
        const info = await apiFetch("/api/clinics/lookup?q=" + encodeURIComponent(raw));
        location.href = targetMode === "reception" ? info.receptionUrl : info.url;
      } catch (err) {
        lookupMsg.textContent = localizeError(err);
      }
    }

    lookupForm.addEventListener("submit", (e) => {
      e.preventDefault();
      resolveClinic("patient");
    });

    openReceptionBtn.addEventListener("click", () => resolveClinic("reception"));

    apiFetch("/api/clinics/default")
      .then((res) => {
        if (!res.clinic) return;
        defaultClinicData = res.clinic;
        renderDefaultCard();
      })
      .catch(() => {});

    applyPortalLang();
  }

  // Create-clinic page logic
  const createForm = $("createClinicForm");
  if (createForm) {
    const nameInput = $("cName");
    const slugInput = $("cSlug");
    const slugPreview = $("slugPreview");
    const waInput = $("cWhatsapp");
    const langBtn = $("langToggleBtn");
    const hoursPicker = initHoursPicker($("cHoursPicker"));
    const validateWa = attachIndianMobileInput(waInput, {
      boxEl: $("cWaBox"),
      errorEl: $("cWaError"),
      required: false,
    });
    let slugEdited = false;
    let inviteRequired = false;

    function applyNewClinicLang() {
      const hi = getLang() === "hi";
      if (langBtn) langBtn.textContent = hi ? "English" : "हिन्दी";
      $("backHomeLink").textContent = hi ? "होम" : "Back to home";
      $("ncKicker").textContent = hi ? "नया क्लिनिक पंजीकरण" : "Clinic Setup";
      $("ncHeading").textContent = hi ? "अपना क्लिनिक शुरू करें।" : "Set up your clinic.";
      $("ncSub").textContent = hi
        ? "अपने क्लिनिक की जानकारी भरें और 4 अंकों का स्टाफ पिन बनाएं। आपका क्लिनिक कोड और लिंक अपने आप बन जाएगा।"
        : "Fill in your clinic details and choose a private 4-digit Staff PIN. Your clinic gets its own unique Clinic Code and web link automatically.";
      $("lblInvite").textContent = hi ? "पंजीकरण इनवाइट कोड" : "Registration invite code";
      $("lblCName").textContent = hi ? "क्लिनिक का नाम" : "Clinic name";
      $("lblCDoctor").textContent = hi ? "डॉक्टर / सेवा" : "Doctor / service";
      $("lblCHours").textContent = hi ? "क्लिनिक का समय" : "Clinic hours";
      $("lblCPin").textContent = hi ? "स्टाफ पिन बनाएं (4 अंक)" : "Create Staff PIN (4 digits)";
      $("lblCPinConfirm").textContent = hi ? "पिन दोबारा डालें" : "Confirm Staff PIN";
      $("lblOptSummary").textContent = hi
        ? "वैकल्पिक सेटिंग्स (वेब लिंक, क्षमता, व्हाट्सएप)"
        : "Optional settings (web link, capacity, WhatsApp)";
      $("createSubmitBtn").textContent = hi
        ? "क्लिनिक बनाएं और रिसेप्शन खोलें"
        : "Create clinic & open reception";
    }

    if (langBtn) {
      langBtn.addEventListener("click", () => {
        setLang(getLang() === "hi" ? "en" : "hi");
        applyNewClinicLang();
      });
    }

    apiFetch("/api/clinics/creation-policy")
      .then((p) => {
        inviteRequired = Boolean(p && p.inviteRequired);
        $("inviteField").classList.toggle("hidden", !inviteRequired);
        if (inviteRequired) $("cInvite").required = true;
      })
      .catch(() => {});

    slugInput.addEventListener("input", () => {
      slugEdited = true;
      const clean = slugInput.value.toLowerCase().replace(/[^a-z0-9-]/g, "");
      slugInput.value = clean;
      slugPreview.textContent = "Link: /c/" + (clean || "your-clinic");
    });

    nameInput.addEventListener("input", () => {
      if (slugEdited) return;
      const auto = nameInput.value
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, "-")
        .replace(/^-+|-+$/g, "")
        .slice(0, 40);
      slugInput.value = auto;
      slugPreview.textContent = "Link: /c/" + (auto || "your-clinic");
    });

    createForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const hi = getLang() === "hi";
      const errEl = $("createError");
      errEl.textContent = "";
      if (!validateWa()) {
        errEl.textContent = hi
          ? "क्लिनिक व्हाट्सएप नंबर जांचें।"
          : "Check the optional clinic WhatsApp number.";
        return;
      }
      const pin = $("cPin").value;
      const pinConfirm = $("cPinConfirm").value;
      if (pin !== pinConfirm) {
        errEl.textContent = hi ? "दोनों पिन मेल नहीं खा रहे हैं।" : "Staff PIN entries do not match.";
        return;
      }
      if (!slugInput.value.trim()) {
        slugInput.value = "clinic-" + Math.floor(1000 + Math.random() * 9000);
      }
      const hoursVal = hoursPicker ? hoursPicker.getValue() : "";
      if (!hoursVal) {
        errEl.textContent = hi
          ? "क्लिनिक खुलने और बंद होने का सही समय चुनें।"
          : "Check the clinic opening and closing times.";
        return;
      }

      const btn = $("createSubmitBtn");
      btn.disabled = true;
      try {
        const res = await apiFetch("/api/clinics", {
          method: "POST",
          body: {
            inviteCode: inviteRequired ? $("cInvite").value.trim() : "",
            name: nameInput.value.trim(),
            slug: slugInput.value.trim().toLowerCase(),
            doctor: $("cDoctor").value.trim(),
            hours: hoursVal,
            whatsapp: waInput.value.trim(),
            capacity: Number($("cCapacity").value),
            minutesPerPatient: Number($("cMinutes").value),
            username: $("cUser").value.trim().toLowerCase(),
            displayName: $("cDisplay").value.trim(),
            pin,
          },
        });
        toast((hi ? "क्लिनिक बन गया! कोड: " : "Clinic created. Clinic Code: ") + res.clinicCode);
        location.href = res.receptionUrl;
      } catch (err) {
        errEl.textContent = localizeError(err);
      } finally {
        btn.disabled = false;
      }
    });

    applyNewClinicLang();
  }
})();
