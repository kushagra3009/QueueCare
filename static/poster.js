/* Printable Clinic QR Poster (/c/<slug>/poster) */
(function () {
  "use strict";
  const { $, apiFetch, clinicSlugFromLocation, toast } = window.QC;

  const slug = clinicSlugFromLocation();
  $("backReceptionLink").href = `/c/${encodeURIComponent(slug)}/reception`;
  $("posterQrImg").src = `/c/${encodeURIComponent(slug)}/qr.svg`;
  $("posterUrlText").textContent = `${location.origin}/c/${slug}`;

  $("printPosterBtn").addEventListener("click", () => window.print());

  apiFetch(`/c/${encodeURIComponent(slug)}/api/public/state`)
    .then((data) => {
      const cfg = data.config;
      document.title = `${cfg.name} QR Poster | QueueCare`;
      $("posterClinicName").textContent = cfg.name;
      $("posterDoctor").textContent = cfg.doctor;
      $("posterHours").textContent = `Hours: ${cfg.hours}`;
      $("posterCodeText").textContent = `Clinic Code: ${data.clinicCode || data.slug}`;
    })
    .catch((err) => toast(err.message));
})();
