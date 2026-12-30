/* QR code for the application receipt.
 * The QR holds only a link to the Status page with the reference code filled in. It contains no
 * email, name or other personal data, and the status page still asks for the registered email,
 * so a lost or photographed receipt does not expose the application.
 * Uses the vendored qrcode-generator library (MIT) and renders to a data: image (allowed by CSP). */
(function () {
  'use strict';

  function statusUrl(ref) {
    return location.origin + '/?ref=' + encodeURIComponent(ref) + '#status';
  }

  window.renderReceiptQr = function (ref) {
    const box = document.getElementById('receiptQr');
    if (!box || !ref || typeof qrcode !== 'function') return;
    const qr = qrcode(0, 'M'); // type 0 = pick the smallest size that fits
    qr.addData(statusUrl(ref));
    qr.make();
    const img = document.createElement('img');
    img.src = qr.createDataURL(5, 2);
    img.alt = 'QR code: scan to open your application status page';
    img.className = 'receipt-qr-img';
    box.replaceChildren(img);
    const hint = document.getElementById('receiptQrHint');
    if (hint) hint.textContent = 'Scan with your phone to open the Status page. You will still need your registered email.';
  };

  // Opened from a QR scan (/?ref=CAP-...): show a human check first, then open the Status page.
  function openStatus(ref) {
    const input = document.querySelector('#statusCheckForm input[name="reference_code"]');
    if (input) input.value = ref.toUpperCase();
    const link = document.querySelector('[data-tab-target="tab-status"]');
    if (link) link.click();
    const email = document.querySelector('#statusCheckForm input[name="email"]');
    if (email) email.focus();
  }

  window.addEventListener('load', async function () { // after portal.js has wired the tab navigation
    const ref = new URLSearchParams(location.search).get('ref');
    if (!ref || !/^[A-Za-z0-9-]{6,40}$/.test(ref)) return;
    const modal = document.getElementById('qrGateModal');
    const box = document.getElementById('qrGateWidget');
    const err = document.getElementById('qrGateError');
    let siteKey = null;
    try {
      const cfg = await Api.request('/v1/portal/captcha-config');
      if (cfg.enabled) siteKey = cfg.site_key;
    } catch (_) { /* fall through to the no-widget path */ }
    if (!modal || !box || !siteKey || !window.turnstile) { openStatus(ref); return; }
    modal.classList.add('active');
    window.turnstile.render(box, {
      sitekey: siteKey,
      callback: async function (token) {
        try {
          await Api.request('/v1/portal/verify-human', { method: 'POST', body: JSON.stringify({ turnstile_token: token }) });
          modal.classList.remove('active');
          history.replaceState(null, '', location.pathname + '#status'); // drop ?ref= from the address bar
          openStatus(ref);
        } catch (e) {
          err.textContent = 'Verification failed. Please try again.';
          err.classList.remove('hidden');
          window.turnstile.reset();
        }
      },
    });
  });
})();
