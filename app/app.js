'use strict';
const tg = window.Telegram?.WebApp;
const view = document.getElementById('view');
const ICONS = { back: 'M15 5l-7 7 7 7', flag: 'M5 21V4h13l-3 4 3 4H5', x: 'M6 6l12 12M18 6L6 18', send: 'M4 12l16-8-6 16-3-7z',
  check: 'M5 13l5 5 9-11' };
function icon(name) {
  const ns = 'http://www.w3.org/2000/svg', svg = document.createElementNS(ns, 'svg'), path = document.createElementNS(ns, 'path');
  svg.setAttribute('viewBox', '0 0 24 24'); path.setAttribute('d', ICONS[name]); svg.append(path); return svg;
}
const blank = () => ({ channels: [], text: '', button: '', winners: '1', end: '1д', start: '', required: '', media: '', fileName: '',
  captcha: false, premium: false, boost: false, refs: false });
const S = { tab: 'joined', drop: null, data: null, captcha: null, form: blank() };

/* элементы строятся через textContent: чужой текст не станет разметкой */
function el(tag, props = {}, ...kids) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...kids.filter(Boolean));
  return node;
}
const text = (tag, value, cls = '') => el(tag, { className: cls, textContent: value });
const btn = (label, onclick, cls = 'btn') => el('button', { type: 'button', className: cls, textContent: label, onclick });
function toast(message) {
  const t = document.getElementById('toast');
  t.textContent = message; t.classList.add('show');
  clearTimeout(t.timer); t.timer = setTimeout(() => t.classList.remove('show'), 3500);
}
async function api(action, body = {}) {
  const r = await fetch(`/api/${action}`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...body, init: tg?.initData || '' }) });
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || 'Не получилось');
  return j;
}
async function guard(button, work) {
  button.disabled = true;
  try { await work(); } catch (e) { toast(e.message); }
  button.disabled = false;
}
const confirmThen = (question, work) => tg?.showConfirm ? tg.showConfirm(question, ok => ok && work()) : confirm(question) && work();

const STATUS = { scheduled: 'запланирован', active: 'идёт', done: 'завершён', cancelled: 'отменён', failed: 'не опубликован', draft: 'готовится' };
function left(d) {
  if (d.status === 'scheduled') return `старт ${new Date(d.starts * 1000).toLocaleString('ru', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })}`;
  if (d.status !== 'active') return STATUS[d.status];
  if (!d.ends) return `до ${d.max} участников`;
  let s = Math.max(0, d.ends - Math.floor(Date.now() / 1000));
  if (!s) return 'подводим итоги';
  const days = Math.floor(s / 86400); s %= 86400;
  const clock = [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60].map(n => String(n).padStart(2, '0')).join(':');
  return days ? `${days} д ${clock}` : clock;
}

async function open(id) { S.captcha = null; S.drop = await api('drop', { id }); render(); window.scrollTo(0, 0); }
function go(tab) { S.tab = tab; S.drop = null; render(); window.scrollTo(0, 0); }
async function reload() { S.data = await api('state'); render(); }

const brand = () => el('div', { className: 'brand' },
  el('img', { src: 'https://starlify.xyz/emblem-96.png', alt: '' }), text('span', 'Starlify Giveaway'));
const group = (...rows) => el('div', { className: 'group' }, ...rows);
const row = (...kids) => el('div', { className: 'row' }, ...kids);
const mid = (title, sub) => el('span', { className: 'mid' }, text('b', title), sub && text('small', sub));

function listView(title, drops, empty) {
  const live = drops.filter(d => d.status === 'active').length;
  const hero = el('div', { className: 'hero' }, text('span', title, 'muted'), text('div', String(drops.length), 'amt'),
    text('span', live ? `сейчас идёт: ${live}` : 'активных нет', 'muted'));
  const rows = drops.map(d => {
    const b = el('button', { type: 'button', className: 'row', onclick: () => guard(b, () => open(d.id)) },
      el('span', { className: 'ico' + (d.won ? ' win' : '') }, d.won ? icon('check') : (d.channel[0] || '?').toUpperCase()),
      mid(d.title, d.channel),
      el('span', { className: 'right' }, String(d.people), text('small', d.won ? 'победа' : left(d))));
    return b;
  });
  return [brand(), hero, rows.length ? group(...rows) : text('p', empty, 'muted center')];
}

function dropView(d) {
  const run = (button, name, question, extra = {}) => confirmThen(question, () => guard(button, async () => {
    S.drop = await api(name, { id: d.id, ...extra }); await reload();
  }));
  const act = (label, name, onclick) => {
    const b = el('button', { type: 'button', className: 'act' }, el('b', {}, icon(name)), label);
    b.onclick = () => onclick(b); return b;
  };
  const enter = (button, name, extra = {}) => guard(button, async () => {
    const r = await api(name, { id: d.id, ...extra }); toast(r.message); S.drop = r.drop; S.captcha = r.captcha || null; await reload();
  });
  const owner = d.own && ['active', 'scheduled'].includes(d.status);
  const actions = [
    d.link && d.status === 'active' && act('Пригласить', 'send', () => tg?.openTelegramLink(`https://t.me/share/url?url=${encodeURIComponent(d.link)}`)),
    owner && d.status === 'active' && act('Итоги', 'flag', b => run(b, 'finish', 'Подвести итоги сейчас?')),
    owner && act('Отменить', 'x', b => run(b, 'cancel', 'Отменить розыгрыш?')),
  ].filter(Boolean);
  const join = d.status === 'active' && !S.captcha && btn(d.joined ? 'Вы участвуете' : d.button, () => enter(join, 'join'), 'btn primary');
  if (join) join.disabled = d.joined;
  const captcha = S.captcha && !d.joined && el('div', {}, text('h2', `${S.captcha.question} = ?`),
    el('div', { className: 'chips' }, ...S.captcha.options.map(n => btn(String(n), e => enter(e.target, 'captcha', { answer: n }), ''))));
  const facts = group(row(mid('Победителей'), text('span', String(d.winners), 'right')),
    row(mid('Участников'), text('span', String(d.people), 'right')),
    d.tickets && row(mid('Ваших шансов'), text('span', String(d.tickets), 'right')),
    ...d.conditions.map(c => row(mid(c))));
  const channels = d.required.length > 0 && [text('h2', 'Нужно подписаться'), group(...d.required.map(name =>
    el('button', { type: 'button', className: 'row', onclick: () => tg?.openTelegramLink(`https://t.me/${name.slice(1)}`) },
      mid(name), text('span', 'Открыть', 'link'))))];
  const results = d.result && [text('h2', 'Победители'), d.result.length ? group(...d.result.map((w, i) => {
    const swap = d.own && btn('Заменить', () => run(swap, 'reroll', `Заменить ${w.name}?`, { user: w.id }), 'link');
    return row(text('span', String(i + 1), 'ico'), mid(w.name), swap);
  })) : text('p', 'Никто не выполнил условия.', 'muted')];
  const proof = d.proof && btn('Проверить итоги', () => tg?.openLink ? tg.openLink(location.origin + d.proof) : location.assign(d.proof));
  const clock = text('div', left(d), 'amt'); clock.id = 'clock';
  if (!d.ends || d.status !== 'active') clock.style.fontSize = '30px';
  const back = el('button', { type: 'button', className: 'back', ariaLabel: 'Назад', onclick: () => go(S.tab) }, icon('back'));
  return [back, el('div', { className: 'hero' }, text('span', d.channel, 'muted'), clock, text('h2', d.title)),
    actions.length > 0 && el('div', { className: 'actions' }, ...actions),
    d.won && text('p', 'Вы выиграли. Приз выдаёт организатор.', 'center'), captcha, join, facts,
    d.text !== d.title && text('div', d.text, 'text'), ...(channels || []), ...(results || []), proof];
}

function createView() {
  const f = S.form, channels = S.data.channels;
  const head = text('h1', 'Новый розыгрыш');
  if (!channels.length) {
    return [head, text('p', 'Сначала добавьте бота в администраторы своего канала с правом публикации.', 'muted'),
      btn('Добавить в канал', () => tg?.openTelegramLink(`https://t.me/${S.data.bot}?startchannel&admin=post_messages+edit_messages`), 'btn primary'),
      btn('Я добавил', e => guard(e.target, reload))];
  }
  if (!f.channels.length) f.channels = [channels[0].id];
  const field = (label, node, key) => { node.value = f[key]; node.oninput = () => { f[key] = node.value; }; return el('label', { className: 'box' }, label, node); };
  const chips = (label, items) => el('label', {}, label, el('div', { className: 'chips' }, ...items));
  const picks = chips('Каналы (до 5)', channels.map(c => btn(c.title, () => {
    f.channels = f.channels.includes(c.id) ? f.channels.filter(x => x !== c.id) : [...f.channels, c.id].slice(0, 5); render();
  }, f.channels.includes(c.id) ? 'on' : '')));
  const file = el('input', { type: 'file', accept: 'image/jpeg,image/png,image/webp,image/gif,video/mp4' });
  file.onchange = () => guard(file, async () => {
    const body = new FormData(); body.append('init', tg?.initData || ''); body.append('file', file.files[0]);
    toast('Загружаю…');
    const r = await fetch('/api/upload', { method: 'POST', body }); const j = await r.json();
    if (!r.ok) throw new Error(j.error || 'Не получилось');
    f.media = j.media; f.fileName = file.files[0].name; render();
  });
  const media = f.media ? el('label', {}, `Файл: ${f.fileName}`, btn('Убрать', () => { f.media = ''; render(); }))
    : el('label', { className: 'box' }, 'Фото, видео или GIF (необязательно)', file);
  const ends = el('div', { className: 'chips' }, ...[['1 час', '1ч'], ['1 день', '1д'], ['3 дня', '3д'], ['7 дней', '7д']].map(([label, value]) =>
    btn(label, () => { f.end = value; render(); }, f.end === value ? 'on' : '')));
  const options = chips('Условия', [['captcha', 'Капча'], ['premium', 'Только Premium'], ['boost', 'Буст канала'], ['refs', 'Шансы за друзей']]
    .map(([key, label]) => btn(label, () => { f[key] = !f[key]; render(); }, f[key] ? 'on' : '')));
  const submit = btn(f.start ? 'Запланировать' : 'Опубликовать', () => confirmThen(f.start ? 'Запланировать розыгрыш?' : 'Опубликовать пост?', () => guard(submit, async () => {
    const r = await api('create', { ...f, starts: f.start ? Math.floor(new Date(f.start).getTime() / 1000) : 0 });
    S.form = blank(); toast('Готово'); S.tab = 'mine'; await reload(); await open(r.id);
  })), 'btn primary');
  const startInput = field('Начать позже (пусто — сразу)', el('input', { type: 'datetime-local' }), 'start');
  startInput.onchange = render;
  return [head, picks, field('Текст поста: приз и условия', el('textarea', { rows: 6, maxLength: 3000, placeholder: 'Разыгрываем 3 NFT-подарка…' }), 'text'),
    media, field('Текст кнопки', el('input', { maxLength: 30, placeholder: 'Участвовать' }), 'button'),
    field('Победителей', el('input', { type: 'number', min: 1, max: 50, inputMode: 'numeric' }), 'winners'),
    field('Окончание: срок (2ч, 3д) или число участников (100)', el('input', { maxLength: 20 }), 'end'), ends, startInput,
    field('Ещё подписаться на (через пробел, необязательно)', el('input', { placeholder: '@channel', maxLength: 300 }), 'required'),
    options, submit];
}

function render() {
  const screen = S.drop ? dropView(S.drop)
    : S.tab === 'create' ? createView()
    : S.tab === 'mine' ? listView('Мои розыгрыши', S.data.mine, 'Вы ещё не создавали розыгрыши.')
    : listView('Участвую', S.data.joined, 'Нажмите «Участвовать» под постом розыгрыша, и он появится здесь.');
  const key = S.drop ? `d${S.drop.id}` : S.tab;
  const box = el('div', { className: 'view' }, ...screen.filter(Boolean));
  if (view.dataset.key === key) box.style.animation = 'none';
  view.dataset.key = key; view.replaceChildren(box);
  document.getElementById('tabs').style.setProperty('--at', ['joined', 'mine', 'create'].indexOf(S.tab));
  document.querySelectorAll('#tabs button').forEach(b => b.classList.toggle('on', b.dataset.tab === S.tab));
  if (S.drop) tg?.BackButton?.show(); else tg?.BackButton?.hide();
}

setInterval(() => { const c = document.getElementById('clock'); if (c && S.drop) c.textContent = left(S.drop); }, 1000);
document.querySelectorAll('#tabs button').forEach(b => b.onclick = () => { if (S.data) go(b.dataset.tab); });
tg?.ready(); tg?.expand();
tg?.setHeaderColor?.('#141415'); tg?.setBackgroundColor?.('#141415'); tg?.setBottomBarColor?.('#141415');
tg?.BackButton?.onClick(() => go(S.tab));
reload().catch(e => view.replaceChildren(text('p', e.message, 'muted center')));
