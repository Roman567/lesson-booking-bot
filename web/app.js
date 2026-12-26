(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const messagesEl = $('messages');
  const formEl = $('composer');
  const inputEl = $('message-input');
  const sendBtn = $('send-btn');
  const toastEl = $('toast');
  const modePill = $('mode-pill');
  const modePillText = $('mode-pill-text');
  const modeNote = $('mode-note');
  const stats = { free: $('stat-free'), active: $('stat-active'), teachers: $('stat-teachers') };
  const bookingsBody = $('bookings-body');
  const eventsEl = $('events');
  const newStudentBtn = $('new-student-btn');
  const resetChatBtn = $('reset-chat-btn');
  const footerModeEl = $('footer-mode');
  const settingsLinkEl = $('settings-link');

  const STORAGE_KEY = 'mayak_booking_chat_id';
  const params = new URLSearchParams(window.location.search);

  function randomChatId() {
    const rnd = (window.crypto && typeof window.crypto.randomUUID === 'function')
      ? window.crypto.randomUUID()
      : Math.random().toString(36).slice(2) + Date.now().toString(36);
    return 'web-' + rnd;
  }

  let chatId = params.get('chat') || sessionStorage.getItem(STORAGE_KEY) || randomChatId();
  sessionStorage.setItem(STORAGE_KEY, chatId);
  if (params.get('chat')) {
    const url = new URL(window.location.href);
    url.searchParams.delete('chat');
    window.history.replaceState({}, '', url.pathname + url.search + url.hash);
  }

  let busy = false;
  let typingEl = null;
  let toastTimer = null;
  const seenBookingIds = new Set();
  let overviewLoaded = false;

  // ------------------------------------------------------------------ API

  async function api(path, payload) {
    const resp = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload || {}),
    });
    let data = null;
    try { data = await resp.json(); } catch (err) { data = null; }
    if (!resp.ok) {
      throw new Error((data && data.error) || 'Сервер вернул ошибку ' + resp.status);
    }
    return data;
  }

  // ------------------------------------------------------------------ сообщения

  function scrollToBottom() {
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  function showToast(text) {
    if (!text) return;
    toastEl.textContent = text;
    toastEl.classList.add('show');
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => toastEl.classList.remove('show'), 2600);
  }

  function addMessage(text, sender, buttons, extraClass) {
    const bubble = document.createElement('div');
    bubble.className = 'bubble ' + sender + (extraClass ? ' ' + extraClass : '');
    bubble.textContent = text;

    if (Array.isArray(buttons) && buttons.length) {
      const actions = document.createElement('div');
      actions.className = 'bubble-actions';
      buttons.forEach((row) => {
        if (!Array.isArray(row) || !row.length) return;
        const rowEl = document.createElement('div');
        rowEl.className = 'btn-row';
        row.forEach((btn) => {
          let el;
          if (btn.url) {
            el = document.createElement('a');
            el.href = btn.url;
            el.target = '_blank';
            el.rel = 'noopener noreferrer';
          } else {
            el = document.createElement('button');
            el.type = 'button';
            el.addEventListener('click', () => onButtonClick(btn.text, btn.data));
          }
          el.className = 'chat-btn';
          el.textContent = btn.text;
          rowEl.appendChild(el);
        });
        actions.appendChild(rowEl);
      });
      if (actions.childElementCount) bubble.appendChild(actions);
    }

    messagesEl.appendChild(bubble);
    scrollToBottom();
    return bubble;
  }

  function showTyping() {
    hideTyping();
    typingEl = document.createElement('div');
    typingEl.className = 'bubble bot typing';
    typingEl.setAttribute('aria-label', 'Бот печатает');
    typingEl.innerHTML = '<span></span><span></span><span></span>';
    messagesEl.appendChild(typingEl);
    scrollToBottom();
  }

  function hideTyping() {
    if (typingEl && typingEl.parentNode) typingEl.parentNode.removeChild(typingEl);
    typingEl = null;
  }

  function renderReply(reply) {
    if (!reply) return;
    (reply.messages || []).forEach((msg) => addMessage(msg.text, 'bot', msg.buttons));
    if (reply.toast) showToast(reply.toast);
  }

  function setBusy(value) {
    busy = value;
    sendBtn.disabled = value;
  }

  async function sendText(rawText) {
    const text = (rawText || '').trim();
    if (!text || busy) return;
    setBusy(true);
    addMessage(text, 'user');
    inputEl.value = '';
    showTyping();
    try {
      const reply = await api('api/message', { chat_id: chatId, text });
      hideTyping();
      renderReply(reply);
    } catch (err) {
      hideTyping();
      addMessage('Не удалось получить ответ: ' + err.message, 'bot', [], 'error');
    } finally {
      setBusy(false);
      refreshOverview();
      inputEl.focus();
    }
  }

  async function onButtonClick(label, data) {
    if (!data || busy) return;
    setBusy(true);
    addMessage(label, 'user', null, 'action');
    showTyping();
    try {
      const reply = await api('api/callback', { chat_id: chatId, data });
      hideTyping();
      renderReply(reply);
    } catch (err) {
      hideTyping();
      addMessage('Не удалось выполнить действие: ' + err.message, 'bot', [], 'error');
    } finally {
      setBusy(false);
      refreshOverview();
    }
  }

  async function startConversation() {
    hideTyping();
    messagesEl.innerHTML = '';
    showTyping();
    try {
      const reply = await api('api/message', { chat_id: chatId, text: '/start' });
      hideTyping();
      renderReply(reply);
    } catch (err) {
      hideTyping();
      addMessage('Не удалось связаться с ботом: ' + err.message + '. Проверьте, что сервер запущен.', 'bot', [], 'error');
    }
  }

  // ------------------------------------------------------------------ правая колонка

  function cell(text, className) {
    const td = document.createElement('td');
    if (className) td.className = className;
    td.textContent = text == null ? '' : String(text);
    return td;
  }

  function renderOverview(data) {
    // режим
    const isGoogle = data.mode === 'google' || data.mode === 'hosted_google';
    const isHosted = data.mode === 'hosted' || data.mode === 'hosted_google';
    if (isGoogle) {
      modePill.classList.remove('pill-local');
      modePill.classList.add('pill-google');
      modePillText.textContent = 'Google Таблицы подключены';
      if (data.mode === 'hosted_google') {
        modeNote.textContent = 'Демо работает с настоящей Google Таблицей: бот читает «Расписание» и пишет в «Записи». Телефоны и имена учеников из Telegram в публичной таблице скрыты. ';
        if (data.sheet_url) {
          const link = document.createElement('a');
          link.href = data.sheet_url;
          link.target = '_blank';
          link.rel = 'noopener noreferrer';
          link.className = 'panel-note-link';
          link.textContent = 'Открыть Google Таблицу →';
          modeNote.appendChild(link);
        }
        if (footerModeEl) footerModeEl.textContent = 'Публичное демо · Google Таблицы';
      } else {
        modeNote.textContent = 'Бот читает расписание и пишет записи в Google Таблицу. Таблица ниже показывает те же данные.';
        if (data.sheet_url) {
          const link = document.createElement('a');
          link.href = data.sheet_url;
          link.target = '_blank';
          link.rel = 'noopener noreferrer';
          link.className = 'panel-note-link';
          link.textContent = 'Открыть Google Таблицу →';
          modeNote.appendChild(link);
        }
        if (footerModeEl) footerModeEl.textContent = 'Google Таблицы · боевой режим';
      }
      if (settingsLinkEl) settingsLinkEl.hidden = !isHosted;
    } else if (data.mode === 'hosted') {
      modePill.classList.remove('pill-google');
      modePill.classList.add('pill-local');
      modePillText.textContent = 'Демо · таблица на сервере';
      modeNote.textContent = 'Публичное демо на aiacademiya.ru: записи хранятся в общей таблице на сервере и видны другим посетителям (без телефонов). Не вводите реальные персональные данные. Боевой режим — Google Таблицы.';
      if (footerModeEl) footerModeEl.textContent = 'Публичное демо на aiacademiya.ru · учебные данные';
      if (settingsLinkEl) settingsLinkEl.hidden = false;
    } else {
      modePill.classList.remove('pill-google');
      modePill.classList.add('pill-local');
      modePillText.textContent = 'Демо · локальная таблица';
      modeNote.textContent = 'Демо-режим: данные пишутся в локальную таблицу. При подключении Google Таблиц структура листов та же («Расписание», «Исключения», «Записи»).';
      if (footerModeEl) footerModeEl.textContent = 'Локальное демо · без публичного доступа';
      if (settingsLinkEl) settingsLinkEl.hidden = true;
    }

    stats.free.textContent = data.stats.free;
    stats.active.textContent = data.stats.active;
    stats.teachers.textContent = data.stats.teachers;

    // таблица записей
    bookingsBody.innerHTML = '';
    if (!data.bookings.length) {
      const tr = document.createElement('tr');
      const td = document.createElement('td');
      td.colSpan = 7;
      td.className = 'empty';
      td.textContent = 'Пока нет записей — оформите первую в чате.';
      tr.appendChild(td);
      bookingsBody.appendChild(tr);
    } else {
      data.bookings.forEach((row) => {
        const tr = document.createElement('tr');
        const isNew = overviewLoaded && !seenBookingIds.has(row.id) && row.status_key === 'active';
        if (isNew) tr.className = 'flash';
        seenBookingIds.add(row.id);

        tr.appendChild(cell(row.id, 'mono'));
        const dateCell = cell(row.date_short || row.date);
        dateCell.title = row.date;
        tr.appendChild(dateCell);
        tr.appendChild(cell(row.time));
        tr.appendChild(cell(row.teacher));
        tr.appendChild(cell(row.subject));
        const studentCell = cell(row.student);
        if (row.phone) studentCell.title = row.student + ' · ' + row.phone;
        tr.appendChild(studentCell);

        const statusTd = document.createElement('td');
        const badge = document.createElement('span');
        badge.className = 'status-badge status-' + row.status_key;
        badge.textContent = row.status || '—';
        if (row.comment) badge.title = row.comment;
        statusTd.appendChild(badge);
        tr.appendChild(statusTd);
        bookingsBody.appendChild(tr);
      });
    }

    // уведомления администратору
    eventsEl.innerHTML = '';
    if (!data.events.length) {
      const p = document.createElement('p');
      p.className = 'empty';
      p.textContent = 'Пока нет событий. Оформите запись — здесь появится уведомление.';
      eventsEl.appendChild(p);
    } else {
      data.events.forEach((ev) => {
        const item = document.createElement('div');
        item.className = 'event-item';
        const time = document.createElement('div');
        time.className = 'event-time';
        time.textContent = ev.time;
        const text = document.createElement('div');
        text.className = 'event-text';
        text.textContent = ev.text;
        item.appendChild(time);
        item.appendChild(text);
        eventsEl.appendChild(item);
      });
    }

    // заголовок вкладки с названием центра из настроек
    if (data.center_name) document.title = data.center_name + ' — бот записи';
    overviewLoaded = true;
  }

  async function refreshOverview() {
    try {
      const resp = await fetch('api/overview', { cache: 'no-store' });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || 'Ошибка загрузки');
      renderOverview(data);
    } catch (err) {
      modePillText.textContent = 'Нет связи с сервером';
      modePill.classList.add('pill-local');
    }
  }

  // ------------------------------------------------------------------ события

  formEl.addEventListener('submit', (event) => {
    event.preventDefault();
    sendText(inputEl.value);
  });

  resetChatBtn.addEventListener('click', () => {
    if (busy) return;
    startConversation();
  });

  newStudentBtn.addEventListener('click', () => {
    const id = randomChatId();
    const url = new URL(window.location.href);
    url.search = '?chat=' + encodeURIComponent(id);
    url.hash = '';
    window.open(url.toString(), '_blank', 'noopener');
  });

  // ------------------------------------------------------------------ старт

  startConversation();
  refreshOverview();
  window.setTimeout(() => inputEl.focus(), 300);
})();
