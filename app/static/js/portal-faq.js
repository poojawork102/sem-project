/**
 * AdmitShield portal FAQ helper.
 * Static answers only: no backend call, no Gemini, no applicant data is ever sent anywhere.
 * (The AI chatbot stays admin-only because it reads applicant records.)
 */
(function () {
  'use strict';

  const FAQ = [
    { q: 'How do I apply?', a: 'Open the Apply tab, fill the four steps and submit. You get a reference code at the end.' },
    { q: 'How do I check my status?', a: 'Open the Status tab and enter your reference code and the email you applied with.' },
    { q: 'What is the automatic security check?', a: 'Every submission is checked automatically for duplicates and unusual submission patterns. Most applications pass instantly.' },
    { q: 'Why was extra verification requested?', a: 'A CAPTCHA step appears when a submission looks unusual, for example many requests at once. Completing it confirms you are a real person.' },
    { q: 'Can I apply twice?', a: 'Each person should submit one application. Repeated submissions with the same email, phone or statement are flagged for review.' },
  ];

  const fab = document.createElement('button');
  fab.className = 'faq-fab';
  fab.type = 'button';
  fab.setAttribute('aria-label', 'Open help');
  fab.textContent = '?';

  const panel = document.createElement('div');
  panel.className = 'faq-panel';
  const head = document.createElement('div');
  head.className = 'faq-head';
  head.textContent = 'Quick help';
  const body = document.createElement('div');
  body.className = 'faq-body';
  panel.append(head, body);

  function reset() {
    body.textContent = '';
    FAQ.forEach(item => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'faq-q';
      btn.textContent = item.q;
      btn.addEventListener('click', () => {
        reset();
        const answer = document.createElement('div');
        answer.className = 'faq-a';
        answer.textContent = item.a;
        body.prepend(answer);
      });
      body.appendChild(btn);
    });
    const note = document.createElement('div');
    note.className = 'faq-note';
    note.textContent = 'Automated answers. Do not enter personal details here.';
    body.appendChild(note);
  }

  fab.addEventListener('click', () => panel.classList.toggle('open'));
  reset();
  document.body.append(panel, fab);
})();
