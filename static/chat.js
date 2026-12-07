(() => {
  const body = document.body;
  const nickname = body.dataset.nickname;
  const maxContent = Number(body.dataset.maxContent);
  const heartbeatMs = Number(body.dataset.heartbeat) * 1000;

  const messageList = document.getElementById('message-list');
  const messagesBox = document.getElementById('messages');
  const loadOlderBtn = document.getElementById('load-older');
  const composer = document.getElementById('composer');
  const sendBtn = document.getElementById('send-btn');
  const counter = document.getElementById('char-counter');
  const toastEl = document.getElementById('toast');
  const onlineList = document.getElementById('online-list');
  const onlineCount = document.getElementById('online-count');
  const onlineCountTop = document.getElementById('online-count-top');
  const degradedBanner = document.getElementById('degraded-banner');

  const known = new Set();
  let afterTs = 0;
  let reachedEarliest = false;

  document.querySelectorAll('.msg').forEach((el) => {
    known.add(el.dataset.idem);
    afterTs = Math.max(afterTs, Number(el.dataset.ts) || 0);
  });

  function hhmm(ts) {
    return new Date(ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  }

  function buildMessage(msg) {
    const article = document.createElement('article');
    article.className = 'msg' + (msg.nickname === nickname ? ' mine' : '');
    article.dataset.idem = msg.idem_key;
    article.dataset.ts = msg.sent_at;

    const meta = document.createElement('div');
    meta.className = 'msg-meta';
    const who = document.createElement('span');
    who.className = 'who';
    who.textContent = msg.nickname;
    const time = document.createElement('time');
    time.textContent = hhmm(msg.sent_at);
    meta.append(who, time);

    const text = document.createElement('div');
    text.className = 'msg-text';
    text.textContent = msg.content;

    article.append(meta, text);
    return article;
  }

  function isNearBottom() {
    return messagesBox.scrollHeight - messagesBox.scrollTop - messagesBox.clientHeight < 140;
  }

  function appendMessage(msg, options) {
    if (!msg || !msg.idem_key || known.has(msg.idem_key)) return;
    const near = isNearBottom();
    known.add(msg.idem_key);
    afterTs = Math.max(afterTs, Number(msg.sent_at) || 0);

    const empty = document.getElementById('empty-tip');
    if (empty) empty.remove();

    messageList.appendChild(buildMessage(msg));
    if ((options && options.scroll) || near) {
      messagesBox.scrollTop = messagesBox.scrollHeight;
    }
  }

  function toast(text) {
    toastEl.textContent = text;
    toastEl.classList.add('show');
    clearTimeout(toast._timer);
    toast._timer = setTimeout(() => toastEl.classList.remove('show'), 3200);
  }

  function redirectLogin() {
    window.location.href = '/login?reason=expired';
  }

  function setDegraded(flag) {
    if (degradedBanner) degradedBanner.hidden = !flag;
  }

  function setOnline(members) {
    const list = members || [];
    onlineCount.textContent = list.length;
    onlineCountTop.textContent = list.length;
    onlineList.innerHTML = '';
    list.forEach((name) => {
      const li = document.createElement('li');
      li.className = 'online-item' + (name === nickname ? ' self' : '');
      const dot = document.createElement('span');
      dot.className = 'dot';
      li.append(dot, document.createTextNode(name));
      if (name === nickname) {
        const em = document.createElement('em');
        em.textContent = '我';
        li.appendChild(em);
      }
      onlineList.appendChild(li);
    });
  }

  async function pollLatest() {
    try {
      const res = await fetch('/api/latest?after_ts=' + afterTs, { cache: 'no-store' });
      if (res.status === 401) return redirectLogin();
      if (!res.ok) return;
      const data = await res.json();
      if (!data.ok) return;
      setDegraded(data.degraded);
      data.messages.forEach((msg) => appendMessage(msg));
    } catch (err) {
      /* 网络抖动交给下一次轮询 */
    }
  }

  async function refreshOnline() {
    try {
      const res = await fetch('/api/online', { cache: 'no-store' });
      if (res.status === 401) return redirectLogin();
      if (!res.ok) return;
      const data = await res.json();
      if (!data.ok) return;
      setOnline(data.members);
      setDegraded(data.degraded);
    } catch (err) { /* ignore */ }
  }

  async function heartbeat() {
    try {
      const res = await fetch('/api/heartbeat', { method: 'POST' });
      if (res.status === 401) return redirectLogin();
      if (!res.ok) return;
      const data = await res.json();
      onlineCount.textContent = data.count;
      onlineCountTop.textContent = data.count;
      setDegraded(data.degraded);
    } catch (err) { /* ignore */ }
  }

  function updateCounter() {
    counter.textContent = composer.value.length + '/' + maxContent;
  }

  async function sendMessage() {
    const text = composer.value.trim();
    if (!text) {
      toast('消息内容不能为空');
      return;
    }
    if (text.length > maxContent) {
      toast('单条消息不能超过 ' + maxContent + ' 字');
      return;
    }

    sendBtn.disabled = true;
    try {
      const res = await fetch('/api/send', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ content: text }),
      });
      if (res.status === 401) return redirectLogin();
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        if (data.remaining) toast('重复内容，请 ' + data.remaining + ' 秒后再试');
        else toast(data.error || '发送失败，请重试');
        return;
      }
      appendMessage(data.message, { scroll: true });
      composer.value = '';
      composer.style.height = 'auto';
      updateCounter();
    } catch (err) {
      toast('网络异常，请重试');
    } finally {
      sendBtn.disabled = false;
    }
  }

  async function loadOlder() {
    const first = messageList.querySelector('.msg');
    if (!first) {
      reachedEarliest = true;
      loadOlderBtn.textContent = '已经到最早一页了';
      loadOlderBtn.disabled = true;
      return;
    }

    loadOlderBtn.disabled = true;
    const anchor = first.dataset.idem;
    const oldHeight = messagesBox.scrollHeight;
    try {
      const res = await fetch('/api/history?anchor_idem=' + encodeURIComponent(anchor), {
        cache: 'no-store',
      });
      if (res.status === 401) return redirectLogin();
      const data = await res.json().catch(() => ({}));
      if (res.status === 409) {
        toast(data.error || '消息正在归档，请稍后再试');
        return;
      }
      if (!res.ok || !data.ok) {
        toast(data.error || '历史消息加载失败');
        return;
      }

      const frag = document.createDocumentFragment();
      data.messages.forEach((msg) => {
        if (!known.has(msg.idem_key)) {
          known.add(msg.idem_key);
          frag.appendChild(buildMessage(msg));
        }
      });
      messageList.insertBefore(frag, first);
      messagesBox.scrollTop += messagesBox.scrollHeight - oldHeight;

      if (!data.has_more) {
        reachedEarliest = true;
        loadOlderBtn.textContent = '已经到最早一页了';
        loadOlderBtn.disabled = true;
      }
    } catch (err) {
      toast('网络异常，请重试');
    } finally {
      if (!reachedEarliest) loadOlderBtn.disabled = false;
    }
  }

  composer.addEventListener('input', () => {
    updateCounter();
    composer.style.height = 'auto';
    composer.style.height = Math.min(composer.scrollHeight, 120) + 'px';
  });

  composer.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      sendMessage();
    }
  });

  sendBtn.addEventListener('click', sendMessage);
  loadOlderBtn.addEventListener('click', loadOlder);
  document.getElementById('logout-btn').addEventListener('click', async () => {
    try {
      await fetch('/logout', { method: 'POST' });
    } catch (err) { /* ignore */ }
    window.location.href = '/login';
  });

  updateCounter();
  messagesBox.scrollTop = messagesBox.scrollHeight;
  pollLatest();
  refreshOnline();
  heartbeat();

  setInterval(pollLatest, 2000);
  setInterval(refreshOnline, 5000);
  setInterval(heartbeat, heartbeatMs);
})();
