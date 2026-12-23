// AI Hub — студия. Без фреймворков: хеш-роутер, рендер строками, опрос состояния раз в 1.5 с.
'use strict';

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const app = $('#app');

async function api(method, url, body) {
  const r = await fetch(url, { method, headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `${r.status} ${r.statusText}`);
  return data;
}
let toastT;
function toast(msg, err = false) {
  const t = $('#toast'); t.textContent = msg; t.className = 'toast' + (err ? ' err' : ''); t.hidden = false;
  clearTimeout(toastT); toastT = setTimeout(() => (t.hidden = true), err ? 6000 : 2600);
}
const guard = (fn) => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message, true); } };

const STAGES = [
  ['script', 'Сценарий', 'LLM пишет план, сцены и экран; проверяет факты'],
  ['images', 'Картинки', 'ComfyUI рисует картинки для сцен-карточек'],
  ['voice', 'Озвучка', 'Голос по сценам и тайминг слов для субтитров'],
  ['preview', 'Превью', 'Живой предпросмотр и кадры сцен — проверить до рендера'],
  ['final', 'Видео', 'Рендер, звук, сборка mp4 и субтитров'],
];
const STAGE_NAME = Object.fromEntries(STAGES.map(([k, n]) => [k, n]));
const LAYOUTS = { question: 'Вопрос', title: 'Заголовок', statement: 'Мысль', stat: 'Число', bars: 'Столбики', compare: 'Сравнение',
  timeline: 'Таймлайн', steps: 'Шаги', chips: 'Теги', bullets: 'Список', quote: 'Цитата', image: 'Картинка' };
const TRANS = ['cut', 'panel', 'slide', 'zoom', 'fade'];
const CAMS = ['push-in', 'pull-out', 'pan-left', 'pan-right', 'tilt-up', 'static'];
const THEMES = { ink: 'Ink — тёмная', volt: 'Volt — синяя', chalk: 'Chalk — светлая', ember: 'Ember — фиолетовая' };
// какие поля показывать у макета
const ITEM_FIELDS = { bars: ['label', 'value'], compare: ['label', 'value', 'note'], timeline: ['label', 'note'], steps: ['label'],
  chips: ['label', 'value'], bullets: ['label', 'note'] };
const HAS_TEXT = new Set(['title', 'statement', 'question', 'image', 'stat', 'quote']);
const HAS_NUM = new Set(['stat']);
const HAS_UNIT = new Set(['stat', 'bars', 'compare']);
const CPS = 13;   // символов речи в секунду — для оценки длины

// ── глобальное состояние ───────────────────────────────────────────────────
const S = { state: null, route: [], proj: null, film: null, dirty: false, tab: null, settings: null, lastJob: null };

// ── опрос ──────────────────────────────────────────────────────────────────
async function poll() {
  try {
    const st = await api('GET', '/api/state');
    S.state = st; drawTop();
    const job = st.job;
    const key = job ? `${job.id}:${job.status}` : '';
    if (S.route[0] === 'p' && S.proj) {
      const mine = job && job.project === S.proj.id;
      if (mine && job.status === 'running') drawJob(job);
      if (S.lastJob !== key && mine) { await loadProject(false); }      // задача началась или закончилась — обновить
    }
    if (S.route[0] === 'projects' && S.lastJob !== key) renderProjects();
    if (S.route[0] === 'services') drawServices();
    S.lastJob = key;
  } catch (e) { /* сервер перезапускается */ }
  setTimeout(poll, 1500);
}

function fmtEta(s) { if (!s) return ''; return s < 90 ? `~${Math.round(s)} с` : `~${Math.round(s / 60)} мин`; }

function drawTop() {
  const st = S.state; if (!st) return;
  $('#svcdots').innerHTML = Object.entries(st.services).map(([k, v]) => `<span class="dot ${v.ok ? 'ok' : 'bad'}" title="${esc(v.label)}: ${v.ok ? 'работает' : 'не запущен'}"></span>`).join('');
  const j = st.job, m = $('#jobmini');
  if (j && j.status === 'running') {
    const p = j.progress || {};
    m.hidden = false;
    m.innerHTML = `<a href="#/p/${esc(j.project)}/${j.stage}" class="t" style="text-decoration:none">${esc(j.project)} · ${esc(STAGE_NAME[j.stage])} ${p.pct != null ? Math.round(p.pct) + '%' : ''} <span class="muted">${esc(p.detail || '')}</span></a>
      <div class="bar"><i style="width:${p.pct || 2}%"></i></div><button class="btn sm icon ghost" title="Остановить" data-act="cancel">✕</button>`;
    $('[data-act=cancel]', m).onclick = guard(cancelJob);
  } else m.hidden = true;
  $$('nav a').forEach((a) => a.classList.toggle('on', a.dataset.nav === S.route[0] || (a.dataset.nav === 'projects' && S.route[0] === 'p')));
}

async function cancelJob() {
  if (!confirm('Остановить текущую задачу?')) return;
  await api('POST', '/api/jobs/cancel'); toast('Остановлено');
}

// ── роутер ─────────────────────────────────────────────────────────────────
window.addEventListener('hashchange', route);
window.addEventListener('beforeunload', (e) => { if (S.dirty) { e.preventDefault(); e.returnValue = ''; } });
async function route() {
  const parts = location.hash.replace(/^#\/?/, '').split('/').filter(Boolean);
  if (S.dirty && S.route[0] === 'p' && (parts[0] !== 'p' || parts[1] !== S.route[1])) {
    if (!confirm('В сценарии есть несохранённые правки. Уйти без сохранения?')) { history.back(); return; }
    S.dirty = false;
  }
  if (!parts.length) S.route = ['projects'];
  else S.route = parts;
  drawTop();
  if (S.route[0] === 'projects') return renderProjects();
  if (S.route[0] === 'photo') return renderPhoto();
  if (S.route[0] === 'settings') return renderSettings();
  if (S.route[0] === 'services') return renderServices();
  if (S.route[0] === 'p') {
    const changed = !S.proj || S.proj.id !== S.route[1];
    S.tab = S.route[2] || null;
    if (changed) { S.proj = null; S.film = null; S.dirty = false; app.innerHTML = '<p class="muted pad">Загрузка проекта…</p>'; await loadProject(true); }
    else drawProject();
  }
}

// ── проекты ────────────────────────────────────────────────────────────────
let NEW = { seconds: 45, orient: 'vertical' };
async function renderProjects() {
  const list = await api('GET', '/api/projects').catch((e) => (toast(e.message, true), []));
  if (S.route[0] !== 'projects') return;
  const focused = document.activeElement?.id === 'idea';
  const draft = $('#idea')?.value ?? '';
  app.innerHTML = `
  <div class="newvideo card">
    <label class="f"><span>Новое видео — о чём?</span>
      <textarea id="idea" placeholder="Например: почему небо голубое, а закат красный">${esc(draft)}</textarea></label>
    <div class="opts">
      <div class="seg" id="secs">${[30, 45, 60, 90].map((s) => `<button data-s="${s}" class="${NEW.seconds === s ? 'on' : ''}">${s} с</button>`).join('')}</div>
      <div class="seg" id="orient"><button data-o="vertical" class="${NEW.orient === 'vertical' ? 'on' : ''}">9:16 Shorts</button><button data-o="horizontal" class="${NEW.orient === 'horizontal' ? 'on' : ''}">16:9</button></div>
      <button class="btn primary" id="create">Написать сценарий →</button>
    </div>
  </div>
  <div class="row" style="margin-bottom:12px"><h2>Проекты</h2><span class="muted">${list.length}</span></div>
  ${list.length ? `<div class="grid">${list.map(projCard).join('')}</div>` : '<div class="empty">Пока пусто — опишите идею выше.</div>'}`;
  if (focused) $('#idea').focus();
  $$('#secs button').forEach((b) => (b.onclick = () => { NEW.seconds = +b.dataset.s; $$('#secs button').forEach((x) => x.classList.toggle('on', x === b)); }));
  $$('#orient button').forEach((b) => (b.onclick = () => { NEW.orient = b.dataset.o; $$('#orient button').forEach((x) => x.classList.toggle('on', x === b)); }));
  $('#create').onclick = guard(async () => {
    const idea = $('#idea').value.trim();
    if (idea.length < 5) return toast('Опишите идею подробнее', true);
    $('#create').disabled = true;
    try {
      const r = await api('POST', '/api/projects', { idea, seconds: NEW.seconds, orient: NEW.orient, start: true });
      location.hash = `#/p/${r.id}/script`;
    } finally { $('#create') && ($('#create').disabled = false); }
  });
}

function stageClass(st, running) {
  if (running) return 'run';
  if (st.approved) return 'approved';
  return st.state === 'done' ? 'done' : st.state === 'stale' ? 'stale' : '';
}
function projCard(p) {
  const runStage = p.running && S.state?.job?.stage;
  return `<a class="pcard" href="#/p/${esc(p.id)}">
    <div class="th" style="${p.thumb ? `background-image:url('${p.thumb}')` : ''}"></div>
    <div class="body"><div class="t">${esc(p.title)}</div>
      <div class="stages">${STAGES.map(([k]) => `<i class="${stageClass(p.status[k], runStage === k)}" title="${STAGE_NAME[k]}: ${p.status[k].state}"></i>`).join('')}</div>
      <div class="small dim">${esc(p.created || '')} · ${esc(p.id)}</div></div></a>`;
}

// ── проект ─────────────────────────────────────────────────────────────────
async function loadProject(full) {
  const id = S.route[1];
  const v = await api('GET', `/api/projects/${id}`).catch((e) => { toast(e.message, true); return null; });
  if (!v || S.route[1] !== id) return;
  S.proj = v;
  if (!S.dirty || full) { S.film = v.film ? JSON.parse(JSON.stringify(v.film)) : null; S.dirty = false; }
  drawProject();
}

function currentStage() {
  if (S.tab) return S.tab;
  const st = S.proj.status;
  const k = STAGES.findIndex(([s]) => !st[s].approved);
  return STAGES[Math.max(0, k)][0];
}
const job = () => (S.state?.job && S.state.job.project === S.proj?.id ? S.state.job : S.proj?.job);
const running = () => job()?.status === 'running';

function drawProject() {
  const v = S.proj; if (!v) return;
  const tab = currentStage(); const j = job();
  const title = S.film?.title || v.meta.idea;
  const scroll = window.scrollY;
  app.innerHTML = `
  <div class="phead"><div class="col" style="gap:4px;flex:1">
      <div class="row"><a href="#/" class="muted small" style="text-decoration:none">← Проекты</a><span class="dim small">${esc(v.id)}</span></div>
      <h1>${esc(title)}</h1><div class="idea">${esc(v.meta.idea)}</div>
      <div class="row small muted">${v.meta.seconds} с · ${v.meta.orient === 'horizontal' ? '16:9' : '9:16'} ${S.film?.models ? `· модели: ${esc(Object.entries(S.film.models).filter(([, m]) => m).map(([k, m]) => `${k} ${m}`).join(', '))}` : ''}</div></div>
    <button class="btn ghost danger sm" id="del">В корзину</button></div>
  <div class="stepper">${STAGES.map(([k, name], i) => {
    const st = v.status[k]; const isRun = j?.status === 'running' && j.stage === k;
    const cls = stageClass(st, isRun);
    const ic = isRun ? '●' : st.approved ? '✔' : st.state === 'done' ? '✓' : st.state === 'stale' ? '!' : '';
    const word = isRun ? 'идёт…' : st.approved ? 'утверждён' : st.state === 'done' ? 'готов' : st.state === 'stale' ? 'устарел' : 'не сделан';
    return `<button class="step ${cls} ${tab === k ? 'on' : ''}" data-tab="${k}"><span class="n">${i + 1}</span><span class="name">${name}</span>
      <span class="st">${word}${st.note ? ' · ' + esc(st.note) : ''}</span><span class="ic">${ic}</span></button>`;
  }).join('')}</div>
  <div id="jobbox"></div>
  <div id="tab"></div>`;
  $$('.step').forEach((b) => (b.onclick = () => { location.hash = `#/p/${v.id}/${b.dataset.tab}`; }));
  $('#del').onclick = guard(async () => {
    if (!confirm('Переместить проект в корзину (projects/_trash)?')) return;
    await api('DELETE', `/api/projects/${v.id}`); S.dirty = false; location.hash = '#/';
  });
  drawJob(j);
  ({ script: tabScript, images: tabImages, voice: tabVoice, preview: tabPreview, final: tabFinal })[tab]();
  window.scrollTo(0, scroll);
}

function drawJob(j) {
  const box = $('#jobbox'); if (!box) return;
  const last = S.proj?.meta?.last_job;
  if (j && j.status === 'running') {
    const p = j.progress || {};
    box.innerHTML = `<div class="card jobpanel"><div class="row"><b>${esc(STAGE_NAME[j.stage])}${j.scenes?.length ? ' · ' + esc(j.scenes.join(', ')) : ''}</b>
      <span class="muted">${p.pct != null ? Math.round(p.pct) + '%' : 'запуск…'} ${esc(p.detail || '')} ${p.pct < 100 ? fmtEta(p.eta) : ''}</span>
      <span class="spacer"></span><span class="dim small">${Math.round(j.elapsed || 0)} с</span><button class="btn sm danger" id="cancel">Остановить</button></div>
      <div class="bar big" style="margin-top:10px"><i style="width:${p.pct || 1}%"></i></div>
      <pre class="log mono">${esc(j.tail || '')}</pre></div>`;
    $('#cancel').onclick = guard(cancelJob);
  } else if (last && last.status === 'error' && !S.proj._hideErr) {
    box.innerHTML = `<div class="card errbox"><div class="row"><b style="color:var(--err)">Этап «${esc(STAGE_NAME[last.stage])}» упал</b><span class="spacer"></span>
      <button class="btn sm ghost" id="hideerr">Скрыть</button></div><pre>${esc(last.error || '')}</pre></div>`;
    $('#hideerr').onclick = () => { S.proj._hideErr = true; box.innerHTML = ''; };
  } else box.innerHTML = '';
}

async function runStage(stage, opts = {}) {
  if (S.dirty) await saveScript(true);
  const r = await api('POST', `/api/projects/${S.proj.id}/run`, { stage, ...opts });
  if (S.state && r.job) { S.state.job = r.job; S.lastJob = `${r.job.id}:${r.job.status}`; drawTop(); }
  toast(`Запущено: ${STAGE_NAME[stage]}${opts.scenes ? ' · ' + opts.scenes.join(', ') : ''}`);
  S.proj._hideErr = false;
  await loadProject(false);
}
async function approve(stage) {
  if (S.dirty) await saveScript(true);
  const r = await api('POST', `/api/projects/${S.proj.id}/approve`, { stage, value: true, next: true });
  if (S.state && r.job) { S.state.job = r.job; S.lastJob = `${r.job.id}:${r.job.status}`; drawTop(); }
  const i = STAGES.findIndex(([k]) => k === stage);
  const nxt = r.job ? r.job.stage : STAGES[Math.min(i + 1, STAGES.length - 1)][0];
  toast(r.job ? `Утверждено. Запущено: ${STAGE_NAME[r.job.stage]}` : 'Утверждено');
  location.hash = `#/p/${S.proj.id}/${nxt}`;
  await loadProject(false);
}

function tabHeader(stage, buttons) {
  const st = S.proj.status[stage]; const desc = STAGES.find(([k]) => k === stage)[2];
  const canApprove = st.state === 'done' && !st.approved && !running();
  return `<div class="tabbar"><h2>${STAGE_NAME[stage]}</h2><span class="muted small">${desc}</span><span class="spacer"></span>${buttons}
    ${stage !== 'final' ? `<button class="btn primary" data-approve ${canApprove ? '' : 'disabled'} title="${st.approved ? 'Уже утверждён' : st.state !== 'done' ? 'Сначала выполните этап' : ''}">${st.approved ? '✔ Утверждён' : 'Утвердить и дальше →'}</button>` : ''}</div>`;
}
function bindHeader(stage) { const b = $('[data-approve]'); if (b) b.onclick = guard(() => approve(stage)); }

// ── этап 1: сценарий ───────────────────────────────────────────────────────
function tabScript() {
  const box = $('#tab'); const film = S.film; const busy = running();
  if (!film) {
    box.innerHTML = tabHeader('script', `<button class="btn" id="gen" ${busy ? 'disabled' : ''}>Написать сценарий</button>`) +
      `<div class="empty">${busy ? 'Сценарий пишется — смотрите ход выше.' : 'Сценария ещё нет.'}</div>`;
    const g = $('#gen'); if (g) g.onclick = guard(() => runStage('script'));
    return bindHeader('script');
  }
  const total = film.scenes.reduce((a, s) => a + (s.narration || '').length, 0);
  box.innerHTML = tabHeader('script', `
      <span class="chip ${S.dirty ? 'warn' : ''}" id="dirty">${S.dirty ? 'есть несохранённые правки' : 'сохранено'}</span>
      <button class="btn" id="save" ${S.dirty ? '' : 'disabled'}>Сохранить</button>
      <button class="btn ghost" id="regen" ${busy ? 'disabled' : ''}>Переписать заново</button>`) + `
    <div class="card" style="margin-bottom:12px"><div class="grid3">
      <label class="f"><span>Название</span><input type="text" data-p="title" value="${esc(film.title)}"></label>
      <label class="f"><span>Тема оформления</span><select data-p="style.theme">${Object.entries(THEMES).map(([k, n]) => `<option value="${k}" ${film.style?.theme === k ? 'selected' : ''}>${n}</option>`).join('')}</select></label>
      <label class="f"><span>Текст диктора</span><input type="text" disabled value="${total} символов ≈ ${Math.round(total / CPS)} с речи · ${film.scenes.length} сцен"></label>
    </div></div>
    <div class="scenes">${film.scenes.map(sceneCard).join('')}</div>
    <div class="row" style="margin:12px 0 18px"><button class="btn" id="addsc">+ Сцена</button></div>
    ${film.plan ? `<details class="fold"><summary>План от модели</summary><pre>${esc(film.plan)}</pre></details>` : ''}
    ${film.check_notes ? `<details class="fold" style="margin-top:8px"><summary>Заметки проверки фактов</summary><pre>${esc(film.check_notes)}</pre></details>` : ''}
    <details class="fold" style="margin-top:8px" id="rawfold"><summary>JSON сценария</summary><textarea id="raw" class="mono" style="min-height:300px;margin-top:8px"></textarea>
      <div class="row" style="margin-top:8px"><button class="btn sm" id="rawapply">Применить JSON</button></div></details>`;
  bindHeader('script');
  $('#save').onclick = guard(() => saveScript());
  $('#regen').onclick = guard(async () => {
    if (!confirm('Переписать весь сценарий заново? Текущий будет заменён (картинки и голос переделаются только там, где изменятся).')) return;
    S.dirty = false; await runStage('script', { force: true });
  });
  $('#addsc').onclick = () => {
    const ids = new Set(film.scenes.map((s) => s.id)); let k = film.scenes.length + 1; while (ids.has('s' + String(k).padStart(2, '0'))) k++;
    film.scenes.push({ id: 's' + String(k).padStart(2, '0'), layout: 'statement', narration: '', heading: '', kicker: '', transition: 'panel', camera: 'push-in', items: [] });
    markDirty(); drawProject();
  };
  $('#rawfold').ontoggle = () => { if ($('#rawfold').open) $('#raw').value = JSON.stringify(film, null, 2); };
  $('#rawapply').onclick = () => {
    try { S.film = JSON.parse($('#raw').value); markDirty(); drawProject(); toast('JSON применён — не забудьте сохранить'); }
    catch (e) { toast('Ошибка JSON: ' + e.message, true); }
  };
  bindSceneInputs();
}

function sceneCard(sc, i) {
  const n = S.film.scenes.length; const L = sc.layout;
  const vOk = S.proj.voice_ok?.[sc.id]; const orig = S.proj.film?.scenes?.find((s) => s.id === sc.id);
  const narrChanged = orig && orig.narration !== sc.narration;
  const fields = ITEM_FIELDS[L];
  const chars = (sc.narration || '').length;
  return `<div class="scene ${narrChanged ? 'changed' : ''}" data-i="${i}">
    <div class="sh"><span class="num">${i + 1}</span><span class="dim small">${esc(sc.id)}</span>
      <select data-p="scenes.${i}.layout" data-rerender>${Object.entries(LAYOUTS).map(([k, nm]) => `<option value="${k}" ${L === k ? 'selected' : ''}>${nm}</option>`).join('')}</select>
      <select data-p="scenes.${i}.transition" title="Переход">${TRANS.map((t) => `<option ${sc.transition === t ? 'selected' : ''}>${t}</option>`).join('')}</select>
      <select data-p="scenes.${i}.camera" title="Камера">${CAMS.map((t) => `<option ${sc.camera === t ? 'selected' : ''}>${t}</option>`).join('')}</select>
      ${vOk ? '<span class="chip ok">голос ✓</span>' : sc.vo_text ? '<span class="chip warn">голос устарел</span>' : ''}
      ${narrChanged ? '<span class="chip warn">реплика изменена</span>' : ''}
      <span class="spacer"></span>
      <button class="btn sm icon ghost" data-mv="-1" ${i === 0 ? 'disabled' : ''} title="Выше">↑</button>
      <button class="btn sm icon ghost" data-mv="1" ${i === n - 1 ? 'disabled' : ''} title="Ниже">↓</button>
      <button class="btn sm icon ghost danger" data-rm title="Удалить сцену">✕</button></div>
    <div class="sb">
      <div class="col">
        <label class="f"><span>На экране (что видит зритель)</span><input type="text" data-p="scenes.${i}.visual" value="${esc(sc.visual)}" placeholder="конкретный предмет, персонаж, метафора"></label>
        <label class="f"><span>Диктор <em class="dim">${chars} симв ≈ ${(chars / CPS).toFixed(1)} с</em></span>
          <textarea class="narr" data-p="scenes.${i}.narration">${esc(sc.narration)}</textarea></label>
        <label class="f"><span>Как сказать <em class="dim">манера для VoxCPM2</em></span><input type="text" data-p="scenes.${i}.delivery" value="${esc(sc.delivery)}" placeholder="спокойно объясняя · с интригой · с лёгкой иронией"></label>
        <div class="ai"><input type="text" placeholder="ИИ: что изменить в сцене? (короче, другой факт, сделай числом…)" data-ai>
          <button class="btn sm" data-rw ${running() ? 'disabled' : ''}>Переписать</button></div>
        ${L === 'image' ? `<label class="f"><span>Промпт картинки (англ.)</span><textarea data-p="scenes.${i}.image_prompt">${esc(sc.image_prompt)}</textarea></label>` : ''}
      </div>
      <div class="col">
        <div class="grid2"><label class="f"><span>Надпись над заголовком</span><input type="text" data-p="scenes.${i}.kicker" value="${esc(sc.kicker)}"></label>
          <label class="f"><span>Иконка</span><input type="text" data-p="scenes.${i}.icon" value="${esc(sc.icon)}" placeholder="эмодзи"></label></div>
        <div class="grid2"><label class="f"><span>Заголовок</span><input type="text" data-p="scenes.${i}.heading" value="${esc(sc.heading)}"></label>
          <label class="f"><span>Выделить слово</span><input type="text" data-p="scenes.${i}.highlight" value="${esc(sc.highlight)}"></label></div>
        ${HAS_TEXT.has(L) ? `<label class="f"><span>${L === 'quote' ? 'Цитата' : 'Подзаголовок'}</span><input type="text" data-p="scenes.${i}.text" value="${esc(sc.text)}"></label>` : ''}
        ${L === 'quote' ? `<label class="f"><span>Автор</span><input type="text" data-p="scenes.${i}.author" value="${esc(sc.author)}"></label>` : ''}
        ${HAS_UNIT.has(L) ? `<div class="grid3">${HAS_NUM.has(L) ? `<label class="f"><span>Число</span><input type="number" step="any" data-p="scenes.${i}.value" data-num value="${esc(sc.value ?? '')}"></label>` : '<span></span>'}
          <label class="f"><span>Перед числом</span><input type="text" data-p="scenes.${i}.prefix" value="${esc(sc.prefix)}"></label>
          <label class="f"><span>Единица</span><input type="text" data-p="scenes.${i}.suffix" value="${esc(sc.suffix)}" placeholder="%, ×, км"></label></div>` : ''}
        ${fields ? `<div class="f small muted">Пункты</div><div class="items">${(sc.items || []).map((it, k) => itemRow(i, k, it, fields)).join('')}</div>
          <div><button class="btn sm ghost" data-additem>+ пункт</button></div>` : ''}
      </div>
    </div></div>`;
}
function itemRow(i, k, it, fields) {
  const cls = fields.length === 1 ? 'l' : fields.join(',') === 'label,value' ? 'lv' : fields.includes('value') ? '' : 'nv';
  const ph = { label: 'подпись', value: 'число', note: 'пояснение' };
  return `<div class="it ${cls}">${fields.map((f) => `<input type="${f === 'value' ? 'number' : 'text'}" step="any" ${f === 'value' ? 'data-num' : ''} placeholder="${ph[f]}" data-p="scenes.${i}.items.${k}.${f}" value="${esc(it[f] ?? '')}">`).join('')}
    <button class="btn sm icon ghost" data-rmitem="${k}" title="Убрать">✕</button></div>`;
}

function setPath(obj, path, val) {
  const ps = path.split('.'); let o = obj;
  for (let k = 0; k < ps.length - 1; k++) { const key = /^\d+$/.test(ps[k]) ? +ps[k] : ps[k]; o[key] ??= {}; o = o[key]; }
  const last = ps[ps.length - 1];
  if (val === '' || val === null) delete o[last]; else o[last] = val;
}
function markDirty() {
  S.dirty = true; const d = $('#dirty'); if (d) { d.textContent = 'есть несохранённые правки'; d.className = 'chip warn'; }
  const s = $('#save'); if (s) s.disabled = false;
}
function bindSceneInputs() {
  $$('[data-p]', $('#tab')).forEach((el) => {
    const ev = el.tagName === 'SELECT' ? 'change' : 'input';
    el.addEventListener(ev, () => {
      let v = el.value;
      if (el.hasAttribute('data-num')) v = v === '' ? '' : Number(v);
      setPath(S.film, el.dataset.p, v); markDirty();
      if (el.hasAttribute('data-rerender')) drawProject();
      if (el.classList.contains('narr')) {             // счётчик символов
        const em = el.closest('label').querySelector('em'); const c = el.value.length; em.textContent = `${c} симв ≈ ${(c / CPS).toFixed(1)} с`;
      }
    });
  });
  $$('.scene', $('#tab')).forEach((card) => {
    const i = +card.dataset.i; const sc = S.film.scenes[i];
    $$('[data-mv]', card).forEach((b) => (b.onclick = () => { const d = +b.dataset.mv; const a = S.film.scenes; [a[i], a[i + d]] = [a[i + d], a[i]]; markDirty(); drawProject(); }));
    $('[data-rm]', card).onclick = () => { if (confirm(`Удалить сцену ${i + 1}?`)) { S.film.scenes.splice(i, 1); markDirty(); drawProject(); } };
    const add = $('[data-additem]', card); if (add) add.onclick = () => { (sc.items ||= []).push({ label: '' }); markDirty(); drawProject(); };
    $$('[data-rmitem]', card).forEach((b) => (b.onclick = () => { sc.items.splice(+b.dataset.rmitem, 1); markDirty(); drawProject(); }));
    $('[data-rw]', card).onclick = guard(async () => {
      if (S.dirty) await saveScript(true);
      const btn = $('[data-rw]', card); btn.disabled = true; btn.textContent = 'Пишу…';
      try {
        const r = await api('POST', `/api/projects/${S.proj.id}/scenes/${sc.id}/rewrite`, { instruction: $('[data-ai]', card).value });
        S.proj = r.view; S.film = JSON.parse(JSON.stringify(r.view.film)); S.dirty = false; drawProject(); toast(`Сцена ${i + 1} переписана`);
      } finally { btn.disabled = false; btn.textContent = 'Переписать'; }
    });
  });
}
async function saveScript(silent = false) {
  const v = await api('PUT', `/api/projects/${S.proj.id}/script`, { film: S.film });
  S.proj = v; S.film = JSON.parse(JSON.stringify(v.film)); S.dirty = false;
  if (!silent) { toast('Сценарий сохранён'); drawProject(); }
}

// ── этап 2: картинки ───────────────────────────────────────────────────────
function tabImages() {
  const box = $('#tab'); const film = S.film; const busy = running();
  if (!film) { box.innerHTML = tabHeader('images', '') + '<div class="empty">Сначала сценарий.</div>'; return bindHeader('images'); }
  const scenes = film.scenes.map((s, i) => [s, i]).filter(([s]) => s.layout === 'image');
  const svcOk = S.state?.services?.image?.ok;
  box.innerHTML = tabHeader('images', `${svcOk ? '' : '<span class="chip err">ComfyUI не запущен</span>'}
      <button class="btn" id="runimg" ${busy ? 'disabled' : ''}>Нарисовать недостающие</button>`) +
    (scenes.length ? `<div class="imgs">${scenes.map(([sc, i]) => {
      const url = S.proj.files.images[sc.id]; const ok = S.proj.image_ok[sc.id];
      return `<div class="card imgcard" data-i="${i}"><div class="row"><b>Сцена ${i + 1}</b><span class="dim small">${esc(sc.id)}</span>
          ${url ? (ok ? '<span class="chip ok">готова</span>' : '<span class="chip warn">промпт изменён</span>') : '<span class="chip">нет</span>'}</div>
        <div class="ph" style="${url ? `background-image:url('${url}')` : ''}">${url ? '' : 'нет картинки'}</div>
        ${sc.visual ? `<div class="small"><b>Задумано:</b> ${esc(sc.visual)}</div>` : ''}
        <div class="small muted"><b>Диктор:</b> ${esc(sc.narration || '')}</div>
        ${sc.image_check ? `<div class="small"><span class="chip ${sc.image_check.match >= 6 ? 'ok' : sc.image_check.match >= 4 ? 'warn' : 'err'}" title="Оценка зрения: показывает ли кадр то, о чём говорит диктор">совпадение ${sc.image_check.match}/10</span>
          <span class="muted"> Видно: ${esc(sc.image_check.desc)}</span>${sc.image_check.problem && sc.image_check.match < 6 ? `<div class="dim">${esc(sc.image_check.problem)}</div>` : ''}</div>` : ''}
        <label class="f"><span>Промпт (англ.)</span><textarea data-p="scenes.${i}.image_prompt">${esc(sc.image_prompt)}</textarea></label>
        <div class="row"><button class="btn sm" data-save>Сохранить промпт</button><button class="btn sm" data-redo ${busy ? 'disabled' : ''}>Перерисовать</button></div></div>`;
    }).join('')}</div>` : '<div class="empty">В этом сценарии нет сцен с картинками — этап можно пропустить.</div>');
  bindHeader('images');
  $('#runimg').onclick = guard(() => runStage('images'));
  bindSceneInputs();
  $$('.imgcard').forEach((c) => {
    const sc = S.film.scenes[+c.dataset.i];
    $('[data-save]', c).onclick = guard(() => saveScript());
    $('[data-redo]', c).onclick = guard(() => runStage('images', { scenes: [sc.id] }));
  });
}

// ── этап 3: озвучка ────────────────────────────────────────────────────────
function tabVoice() {
  const box = $('#tab'); const film = S.film; const busy = running();
  if (!film) { box.innerHTML = tabHeader('voice', '') + '<div class="empty">Сначала сценарий.</div>'; return bindHeader('voice'); }
  const voice = S.settings?.groups?.flatMap((g) => g.items).find((x) => x.key === 'tts.voice')?.value;
  box.innerHTML = tabHeader('voice', `<span class="chip" title="Меняется в настройках">голос: ${esc(voice || '…')}</span>
      <button class="btn" id="runvo" ${busy ? 'disabled' : ''}>Озвучить недостающие</button>
      <button class="btn ghost" id="allvo" ${busy ? 'disabled' : ''}>Переозвучить всё</button>`) + `
    <div class="card" style="padding:0">${film.scenes.map((sc, i) => {
      const url = S.proj.files.voice[sc.id]; const ok = S.proj.voice_ok[sc.id];
      return `<div class="vrow" data-i="${i}"><span class="num" style="font:700 15px var(--head);color:var(--accent)">${i + 1}</span>
        <div><div>${esc(sc.narration)}</div><div class="small dim">${esc(sc.id)} ${sc.vo_duration ? '· ' + sc.vo_duration.toFixed(1) + ' с' : ''}${sc.delivery ? ' · <i>' + esc(sc.delivery) + '</i>' : ''}
          ${ok ? '' : url ? '<span class="chip warn">текст изменён — переозвучить</span>' : '<span class="chip">нет голоса</span>'}</div></div>
        ${url ? `<audio controls preload="none" src="${url}"></audio>` : '<span></span>'}
        <button class="btn sm" data-redo ${busy ? 'disabled' : ''}>${url ? 'Переозвучить' : 'Озвучить'}</button></div>`;
    }).join('')}</div>
    <p class="small muted">Длительность сцен и субтитры считаются по голосу. Реплику можно поправить на вкладке «Сценарий» — переозвучится только эта сцена.</p>`;
  bindHeader('voice');
  $('#runvo').onclick = guard(() => runStage('voice'));
  $('#allvo').onclick = guard(() => confirm('Переозвучить все сцены?') && runStage('voice', { force: true }));
  $$('.vrow').forEach((r) => { const sc = S.film.scenes[+r.dataset.i]; $('[data-redo]', r).onclick = guard(() => runStage('voice', { scenes: [sc.id] })); });
  if (!S.settings) api('GET', '/api/settings').then((s) => { S.settings = s; if (currentStage() === 'voice') tabVoice(); }).catch(() => {});
}

// ── этап 4: превью ─────────────────────────────────────────────────────────
function tabPreview() {
  const box = $('#tab'); const film = S.film; const busy = running();
  if (!film) { box.innerHTML = tabHeader('preview', '') + '<div class="empty">Сначала сценарий.</div>'; return bindHeader('preview'); }
  const horiz = film.format && film.format.w > film.format.h;
  const frames = Object.values(S.proj.files.frames).some(Boolean);
  box.innerHTML = tabHeader('preview', `<button class="btn" id="reload">↻ Обновить плеер</button>
      <button class="btn" id="runprev" ${busy ? 'disabled' : ''}>Сделать кадры сцен</button>`) + `
    <div class="preview ${horiz ? 'h' : ''}">
      <div class="col"><iframe id="player" src="/preview/${S.proj.id}?t=${Date.now()}" title="Предпросмотр"></iframe>
        <span class="small muted">Живой предпросмотр движка — без рендера, сразу после правок сценария (после сохранения).</span></div>
      <div class="col">${frames ? `<h3>Кадры сцен</h3><div class="frames">${film.scenes.map((sc, i) => S.proj.files.frames[sc.id] ?
        `<figure><img src="${S.proj.files.frames[sc.id]}" loading="lazy"><figcaption>${i + 1} · ${esc(LAYOUTS[sc.layout] || sc.layout)}</figcaption></figure>` : '').join('')}</div>` :
        '<div class="empty">Кадров ещё нет. «Сделать кадры сцен» отрисует по кадру на сцену — быстро проверить всё разом.</div>'}</div>
    </div>`;
  bindHeader('preview');
  $('#reload').onclick = guard(async () => { if (S.dirty) await saveScript(true); $('#player').src = `/preview/${S.proj.id}?t=${Date.now()}`; });
  $('#runprev').onclick = guard(() => runStage('preview'));
}

// ── этап 5: видео ──────────────────────────────────────────────────────────
function tabFinal() {
  const box = $('#tab'); const busy = running(); const f = S.proj.files; const st = S.proj.status.final;
  box.innerHTML = tabHeader('final', `<button class="btn primary" id="runfin" ${busy || !S.film ? 'disabled' : ''}>${f.final ? 'Собрать заново' : 'Собрать видео'}</button>`) +
    (f.final ? `${st.state === 'stale' ? '<p><span class="chip warn">сценарий менялся после сборки — соберите заново</span></p>' : ''}
      <video class="final" controls src="${f.final}"></video>
      <div class="row" style="margin-top:10px"><a class="btn" href="${f.final}" download>Скачать mp4</a>${f.srt ? `<a class="btn ghost" href="${f.srt}" download>Субтитры .srt</a>` : ''}</div>`
      : '<div class="empty">Видео ещё не собрано. Нужна готовая озвучка.</div>');
  $('#runfin').onclick = guard(() => runStage('final'));
}

// ── фото: текст и прикреплённые снимки ─────────────────────────────────────
const PH = { files: [], prompt: '', items: [], shown: null };

function renderPhoto() {
  const svcOk = S.state?.services?.image?.ok;
  const shown = PH.shown;
  app.innerHTML = `
  <div class="tabbar"><h2>Фото</h2>
    <span class="muted small">Без снимков — Z-Image по тексту. С одним или двумя — Qwen-Image правит и склеивает.</span></div>
  <div class="photo">
    <div class="card col">
      ${svcOk ? '' : '<div class="row"><span class="chip err">ComfyUI не запущен</span><button class="btn sm" id="phstart">Запустить</button></div>'}
      <label class="f"><span>Что нарисовать или как изменить</span>
        <textarea id="phprompt" rows="6" placeholder="Например: кот на подоконнике, вечерний свет&#10;или со снимками: перенеси кружку из &lt;image2&gt; в руки человека на &lt;image1&gt;">${esc(PH.prompt)}</textarea></label>
      <div class="drop" id="phdrop">Прикрепить фото — перетащите сюда или нажмите<br><span class="dim">до двух, PNG / JPEG / WebP. Первое — холст.</span>
        <input id="phfile" type="file" accept="image/png,image/jpeg,image/webp" multiple hidden></div>
      <div class="phthumbs" id="phthumbs"></div>
      <div class="row"><button class="btn primary" id="phgo">Нарисовать</button><span class="small muted" id="phstatus"></span></div>
    </div>
    <div class="col">
      <div class="card" id="phresult">${shown ? photoFigure(shown) : '<div class="empty">Здесь появится результат.</div>'}</div>
    </div>
  </div>
  <h3 style="margin:22px 0 10px">Недавние</h3>
  <div class="phhist" id="phhist"></div>`;
  drawPhotoThumbs();
  drawPhotoHist();
  $('#phprompt').addEventListener('input', () => { PH.prompt = $('#phprompt').value; });
  const drop = $('#phdrop'); const file = $('#phfile');
  drop.onclick = () => file.click();
  drop.ondragover = (e) => { e.preventDefault(); drop.classList.add('over'); };
  drop.ondragleave = () => drop.classList.remove('over');
  drop.ondrop = (e) => { e.preventDefault(); drop.classList.remove('over'); addPhotoFiles(e.dataTransfer.files); };
  file.onchange = () => { addPhotoFiles(file.files); file.value = ''; };
  $('#phgo').onclick = guard(makePhoto);
  const st = $('#phstart'); if (st) st.onclick = guard(async () => { st.disabled = true; await api('POST', '/api/services/image/start'); toast('Запускаю ComfyUI…'); });
  api('GET', '/api/photo').then((d) => { PH.items = d.items || []; if (S.route[0] === 'photo') drawPhotoHist(); }).catch(() => {});
}
function photoFigure(it) {
  const mode = it.mode === 'edit' ? 'правка' : 'по тексту';
  return `<img class="phout" src="/studio/${it.out}?t=${encodeURIComponent(it.id)}" alt="">
    <div class="small muted">${esc(mode)} · ${esc(it.prompt)}</div>`;
}
function drawPhotoThumbs() {
  const box = $('#phthumbs'); if (!box) return;
  box.innerHTML = PH.files.map((f, i) => `<figure><img src="${f.url}" alt=""><button class="btn sm icon" data-rmph="${i}" title="Убрать">✕</button>
    <figcaption class="dim">${i === 0 ? 'холст' : 'референс'}</figcaption></figure>`).join('');
  $$('[data-rmph]', box).forEach((b) => (b.onclick = (e) => {
    e.stopPropagation();
    const i = +b.dataset.rmph; URL.revokeObjectURL(PH.files[i].url); PH.files.splice(i, 1); drawPhotoThumbs();
  }));
}
function addPhotoFiles(list) {
  for (const f of list) {
    if (PH.files.length >= 2) { toast('Можно прикрепить не больше двух фото', true); break; }
    if (!/^image\/(png|jpeg|webp)$/.test(f.type)) { toast('Нужен PNG, JPEG или WebP', true); continue; }
    PH.files.push({ file: f, url: URL.createObjectURL(f) });
  }
  drawPhotoThumbs();
}
function drawPhotoHist() {
  const box = $('#phhist'); if (!box) return;
  box.innerHTML = PH.items.length ? PH.items.map((it) => `<button class="phitem" data-id="${esc(it.id)}" title="${esc(it.prompt)}">
    <img src="/studio/${it.out}" alt="" loading="lazy"><span>${esc(it.prompt)}</span></button>`).join('')
    : '<div class="empty">Пока пусто.</div>';
  $$('.phitem', box).forEach((b) => (b.onclick = () => {
    const it = PH.items.find((x) => x.id === b.dataset.id); if (!it) return;
    PH.shown = it; $('#phresult').innerHTML = photoFigure(it);
  }));
}
function fileToData(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(r.result);
    r.onerror = () => reject(new Error('не удалось прочитать файл'));
    r.readAsDataURL(file);
  });
}
async function makePhoto() {
  const prompt = $('#phprompt').value.trim();
  PH.prompt = prompt;
  if (prompt.length < 2) return toast('Напишите, что нарисовать или как изменить', true);
  const btn = $('#phgo'); const status = $('#phstatus');
  btn.disabled = true;
  status.textContent = PH.files.length ? 'Qwen меняет фото… около минуты' : 'Z-Image рисует…';
  try {
    const images = [];
    for (const f of PH.files) images.push({ name: f.file.name, data: await fileToData(f.file) });
    const item = await api('POST', '/api/photo', { prompt, images });
    PH.items = [item, ...PH.items.filter((x) => x.id !== item.id)].slice(0, 40);
    PH.shown = item;
    if (S.route[0] === 'photo' && $('#phresult')) { $('#phresult').innerHTML = photoFigure(item); drawPhotoHist(); toast('Готово'); }
    else toast('Фото готово — откройте вкладку «Фото»');
  } finally {
    if (btn) btn.disabled = false;
    if (status) status.textContent = '';
  }
}

// ── настройки ──────────────────────────────────────────────────────────────
async function renderSettings() {
  app.innerHTML = '<p class="muted pad">Загрузка настроек…</p>';
  const s = await api('GET', '/api/settings').catch((e) => (toast(e.message, true), null));
  if (!s || S.route[0] !== 'settings') return;
  S.settings = s;
  const VRAM = (S.state?.vram?.total || 12227) / 1024;
  const def = s.groups[0].items[0].value;
  const modelOpts = (val, optional) => (optional ? `<option value="" ${!val ? 'selected' : ''}>по умолчанию (${esc(def)})</option>` : '') +
    s.models.map((m) => `<option value="${esc(m.name)}" ${val === m.name ? 'selected' : ''}>${esc(m.name)} · ${m.params} · ${m.size_gb} ГБ${m.size_gb > VRAM - 1 ? ' — не влезет в видеопамять, медленно' : ''}</option>`).join('') +
    (val && !s.models.some((m) => m.name === val) ? `<option value="${esc(val)}" selected>${esc(val)} (не установлена)</option>` : '');
  const voiceOpts = (val) => {
    const groups = {}; s.voices.forEach((v) => (groups[v.group] ||= []).push(v));
    return Object.entries(groups).map(([g, vs]) => `<optgroup label="${esc(g)}">${vs.map((v) => `<option value="${esc(v.id)}" ${val === v.id ? 'selected' : ''}>${esc(v.label)}</option>`).join('')}</optgroup>`).join('') +
      (val && !s.voices.some((v) => v.id === val) ? `<option value="${esc(val)}" selected>${esc(val)}</option>` : '');
  };
  const input = (it) => {
    const t = it.type, v = it.value;
    if (t.startsWith('model')) return `<select data-k="${it.key}">${modelOpts(v, t.endsWith('?'))}</select>`;
    if (t === 'voice') return `<select data-k="${it.key}">${voiceOpts(v)}</select>`;
    if (t === 'bool') return `<label class="switch"><input type="checkbox" data-k="${it.key}" ${v ? 'checked' : ''}><span class="small muted">${v ? 'вкл' : 'выкл'}</span></label>`;
    if (t.startsWith('choice:')) return `<select data-k="${it.key}">${t.slice(7).split(',').map((o) => `<option ${o === v ? 'selected' : ''}>${o}</option>`).join('')}</select>`;
    if (t === 'int' || t === 'float') return `<input type="number" step="${t === 'int' ? 1 : 'any'}" data-k="${it.key}" value="${esc(v ?? '')}">`;
    if (t === 'text') return `<textarea data-k="${it.key}" rows="2">${esc(v ?? '')}</textarea>`;
    return `<input type="text" data-k="${it.key}" value="${esc(v ?? '')}">`;
  };
  app.innerHTML = `<div class="tabbar"><h2>Настройки</h2><span class="muted small">Пишутся в ${esc(s.local_file)} поверх config.toml · действуют со следующего запуска этапа</span>
      <span class="spacer"></span><span class="chip" id="schg">без изменений</span><button class="btn primary" id="ssave" disabled>Сохранить</button></div>
    <div class="sgrid">${s.groups.map((g) => `<div class="card"><h3 style="margin-bottom:8px">${esc(g.title)}</h3>
      ${g.items.map((it) => `<div class="sfield ${it.type === 'text' ? 'wide' : ''}"><div class="lab"><b>${esc(it.label)}${it.local ? ' <span class="chip acc" title="Изменено в config.local.toml">своё</span>' : ''}</b><small>${esc(it.hint)}</small></div>${input(it)}</div>`).join('')}</div>`).join('')}
      <div class="card"><h3 style="margin-bottom:8px">Установленные модели Ollama</h3><table class="t"><tr><th>Модель</th><th>Параметры</th><th>Размер</th></tr>
        ${s.models.map((m) => `<tr><td>${esc(m.name)}</td><td>${esc(m.params)}</td><td>${m.size_gb} ГБ ${m.size_gb > VRAM - 1 ? '<span class="chip warn">частично на CPU</span>' : '<span class="chip ok">в видеопамяти</span>'}</td></tr>`).join('')}</table>
        <p class="small muted">Новая модель: <span class="mono">ollama pull &lt;имя&gt;</span> или GGUF через <span class="mono">ollama create</span> (scripts/setup.ps1). Маленькие модели для мелких задач — например qwen3.5:4b.</p></div>
    </div>`;
  const changes = {};
  $$('[data-k]').forEach((el) => {
    el.addEventListener(el.type === 'checkbox' || el.tagName === 'SELECT' ? 'change' : 'input', () => {
      changes[el.dataset.k] = el.type === 'checkbox' ? el.checked : el.value;
      if (el.type === 'checkbox') el.nextElementSibling.textContent = el.checked ? 'вкл' : 'выкл';
      $('#schg').textContent = `изменений: ${Object.keys(changes).length}`; $('#schg').className = 'chip warn'; $('#ssave').disabled = false;
    });
  });
  $('#ssave').onclick = guard(async () => { S.settings = await api('PUT', '/api/settings', { changes }); toast('Настройки сохранены'); renderSettings(); });
}

// ── сервисы ────────────────────────────────────────────────────────────────
function renderServices() { app.innerHTML = '<div id="svc"></div>'; drawServices(); }
function drawServices() {
  const box = $('#svc'); const st = S.state; if (!box) return;
  if (!st) { box.innerHTML = '<p class="muted pad">Загрузка…</p>'; return; }
  const v = st.vram; const pct = v.total ? (100 * v.used) / v.total : 0;
  const hints = { llm: 'Ollama: сценарии и чат', image: 'ComfyUI: Z-Image и правка Qwen-Image', tts: 'Qwen3-TTS и Silero: голос', vox: 'VoxCPM2: голос с интонацией по смыслу', stt: 'faster-whisper: тайминг слов' };
  box.innerHTML = `<div class="tabbar"><h2>Сервисы</h2><span class="muted small">Каждая нейросеть — свой процесс; видеопамять делят по очереди</span></div>
    <div class="sgrid">${Object.entries(st.services).map(([k, s]) => `<div class="card svc"><div class="head"><span class="dot ${s.ok ? 'ok' : 'bad'}"></span><b>${esc(s.label)}</b>
        <span class="spacer"></span>${s.ok ? '<span class="chip ok">работает</span>' : `<button class="btn sm" data-start="${k}">Запустить</button>`}</div>
        <span class="small muted">${hints[k] || ''}</span></div>`).join('')}
      <div class="card svc"><div class="head"><b>Видеопамять</b><span class="spacer"></span><span class="mono">${(v.used / 1024).toFixed(1)} / ${(v.total / 1024).toFixed(1)} ГБ</span></div>
        <div class="bar big"><i style="width:${pct}%;background:${pct > 90 ? 'var(--err)' : pct > 70 ? 'var(--warn)' : 'var(--accent)'}"></i></div>
        <div><button class="btn sm" id="free" ${st.job?.status === 'running' ? 'disabled' : ''}>Выгрузить все модели</button></div></div></div>
    <h3 style="margin:20px 0 8px">Последние задачи</h3>
    ${st.history.length ? `<div class="card" style="padding:4px 8px"><table class="t"><tr><th>Проект</th><th>Этап</th><th>Итог</th><th>Время</th></tr>
      ${st.history.map((j) => `<tr><td><a href="#/p/${esc(j.project)}/${j.stage}">${esc(j.project)}</a></td><td>${esc(STAGE_NAME[j.stage])}${j.scenes?.length ? ' · ' + esc(j.scenes.join(', ')) : ''}</td>
        <td><span class="chip ${j.status === 'done' ? 'ok' : j.status === 'error' ? 'err' : 'warn'}">${j.status}</span></td><td>${Math.round(j.elapsed)} с</td></tr>`).join('')}</table></div>` : '<div class="empty">Задач в этой сессии ещё не было.</div>'}`;
  $$('[data-start]').forEach((b) => (b.onclick = guard(async () => { b.disabled = true; await api('POST', `/api/services/${b.dataset.start}/start`); toast('Запускаю… статус обновится через несколько секунд'); })));
  const fr = $('#free'); if (fr) fr.onclick = guard(async () => { await api('POST', '/api/gpu/free'); toast('Модели выгружены'); });
}

route(); poll();
