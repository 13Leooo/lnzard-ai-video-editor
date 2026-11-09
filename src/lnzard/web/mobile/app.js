import { StudioAPI as api } from './client.js';
const $ = id => document.getElementById(id);
let loggedIn = false, maxBytes = 0, uploadId = '', activeUpload = null, refreshing = false;
let registering = false, mode = 'one', multicamBusy = false, multicamSubmitted = false;
let cameraUploads = ['', '', ''];
let savedMaterials = [], savedIntent = '', savedSubmitted = false;
let batchMaterials = [], batchIntent = '', batchBusy = false, batchSubmitted = false, batchOpened = false;
const labels = {stopped:'安全のため後続を停止しました',waiting:'順番を待っています',analyzing:'動画と音楽を確認しています',editing:'編集中です',rendered:'仕上げています',exporting:'編集データを作っています',finalizing:'保存しています',completed:'できあがり',failed:'編集できませんでした',material:'元素材を保存しました',synchronizing:'3本の音声を合わせています',awaiting_sync:'同期結果の確認待ちです'};
function message(text='') { $('message').textContent = text; }
function route() {
  const view = ['editor','projects','analyze'].includes(location.hash.slice(1)) ? location.hash.slice(1) : 'home';
  document.querySelectorAll('[data-view]').forEach(el => { el.hidden = el.dataset.view !== view; });
  document.querySelectorAll('.studio-nav a').forEach(a => { if (a.hash === '#' + view) a.setAttribute('aria-current','page'); else a.removeAttribute('aria-current'); });
  document.title = ({home:'ホーム', editor:'編集する', projects:'作った動画', analyze:'動画を分析する'}[view]) + ' · L-Nzard Studio';
}
window.addEventListener('hashchange', () => { route(); window.scrollTo(0,0); }); route();
function signedIn(value) {
  loggedIn = value; $('login').hidden = value; $('workspace').hidden = !value;
  if (!value) { batchOpened = false; batchMaterials = []; batchIntent = ''; batchSubmitted = false; $('batch-history').replaceChildren(); $('batch-history').dataset.signature = ''; $('batch-panel').hidden = true; savedTemplates = []; $('template-select').replaceChildren(new Option('使わない（これまでの編集）', '')); api.clear(); uploadId = ''; $('start').hidden = true; $('jobs').replaceChildren(); $('saved-material').replaceChildren(new Option('素材を読み込んでください', '')); savedMaterials = []; savedIntent = ''; savedSubmitted = false; $('jobs').dataset.signature = ''; }
}
api.onExpired(() => { if (activeUpload) activeUpload.abort(); signedIn(false); });
function session(data) { maxBytes = data.max_upload_bytes; $('limit').textContent = `送れるサイズ：${(maxBytes / 1024**3).toFixed(2)} GiBまで（MP4 / MOV）`; signedIn(true); }
let savedTemplates = [];
async function loadTemplates() {
  const loaded = await api.templates();
  if (!loggedIn) return;
  const current = $('template-select').value;
  savedTemplates = loaded;
  $('template-select').replaceChildren(new Option('使わない（これまでの編集）', ''));
  for (const template of savedTemplates) $('template-select').append(new Option(`${template.name} / v${template.version} / ${template.seconds}秒`, template.id));
  $('template-select').value = savedTemplates.some(t => t.id === current) ? current : '';
  describeTemplate();
}
function describeTemplate() {
  const template = savedTemplates.find(t => t.id === $('template-select').value);
  $('template-description').textContent = template ? `${template.name} v${template.version}・${template.seconds}秒。カット構成とカメラ順を使います。ズーム・テロップ・ドロップ映像演出は未対応です。` : '使わない場合はこれまでの編集です。完成動画から名前を付けて保存できます。ズーム・テロップ・ドロップ映像演出は未対応です。';
}
$('templates-refresh').addEventListener('click', async () => {
  $('templates-refresh').disabled = true;
  try { await loadTemplates(); } catch (error) { message(error.message); }
  finally { $('templates-refresh').disabled = false; }
});
$('template-select').addEventListener('change', () => { describeTemplate(); multicamSubmitted = false; multicamReady(); savedIntent = ''; savedSubmitted = false; savedReady(); });
$('new-edit').addEventListener('click', () => { if (registering || multicamBusy) return; $('template-select').value = ''; describeTemplate(); multicamSubmitted = false; multicamReady(); savedIntent = ''; savedSubmitted = false; savedReady(); $('source-mode').value = 'new'; document.querySelector('[data-mode=one]').click(); message('テンプレートを使わず、新しい編集を作ります。'); });
function title(job) { const date = new Date(job.created_at); return `動画 ${job.id.slice(0,6)}${Number.isNaN(date.getTime()) ? '' : ' · ' + date.toLocaleString('ja-JP')}`; }
function sourcePanels() {
  const saved = $('source-mode').value === 'saved' || mode === 'reuse';
  $('upload-panel').hidden = saved || mode === 'three';
  $('multicam-panel').hidden = saved || mode !== 'three';
  $('reuse-panel').hidden = !saved;
}
function savedReady() {
  const item = savedMaterials.find(m => m.id === $('saved-material').value);
  $('saved-simultaneous-label').hidden = !item || item.kind !== 'multicam';
  $('saved-start').disabled = registering || multicamBusy || savedSubmitted || !item || (item.kind === 'multicam' && !$('saved-simultaneous').checked);
  $('material-note').textContent = item ? (item.kind === 'multicam' ? '同期済みの3本を再確認し、未使用の連続時間帯で編集します。' : `使用済み ${item.used_seconds.toFixed(1)}秒。未使用部分だけを使い、不足する場合は停止します。`) : '保存した素材を選んでください。';
}
async function loadMaterials() {
  const data = await api.materials(); if (!loggedIn) return;
  savedMaterials = data.filter(m => mode === 'reuse' || (mode === 'three' ? m.kind === 'multicam' : m.kind === 'single'));
  const current = $('saved-material').value;
  $('saved-material').replaceChildren(new Option(savedMaterials.length ? '使う素材を選ぶ' : '利用できる保存素材がありません', ''));
  for (const item of savedMaterials) $('saved-material').append(new Option(`${item.kind === 'multicam' ? '3カメラ' : '1本'}：${item.name}`, item.id));
  $('saved-material').value = savedMaterials.some(m => m.id === current) ? current : '';
  savedReady();
}
$('source-mode').addEventListener('change', () => { if ($('source-mode').value === 'new' && mode === 'reuse') document.querySelector('[data-mode=one]').click(); sourcePanels(); if ($('source-mode').value === 'saved') loadMaterials().catch(error => message(error.message)); });
$('materials-refresh').addEventListener('click', () => loadMaterials().catch(error => message(error.message)));
$('saved-material').addEventListener('change', () => { savedIntent = ''; savedSubmitted = false; $('saved-simultaneous').checked = false; savedReady(); });
$('saved-simultaneous').addEventListener('change', savedReady);
$('saved-start').addEventListener('click', async () => {
  const item = savedMaterials.find(m => m.id === $('saved-material').value);
  if (!item || registering || multicamBusy || activeUpload || savedSubmitted || (item.kind === 'multicam' && !$('saved-simultaneous').checked)) return;
  if (!window.confirm('未使用の区間だけで編集します。素材不足の場合は停止します。編集を開始しますか？')) return;
  if (!savedIntent) savedIntent = crypto.randomUUID().replaceAll('-', '');
  registering = true; savedReady(); $('template-select').disabled = true; $('saved-material').disabled = true;
  try { await api.savedEdit(item.id, savedIntent, $('template-select').value, item.kind === 'multicam'); savedSubmitted = true; message('保存素材の編集を受け付けました。未使用区間が不足する場合は停止します。'); location.hash = 'projects'; await refresh(); }
  catch (error) { message(error.message + ' 一覧で結果を確認してください。自動では再登録しません。'); }
  finally { registering = false; $('template-select').disabled = false; $('saved-material').disabled = false; savedReady(); }
});
function batchControls() {
  const item = batchMaterials.find(m => m.id === $('batch-material').value);
  $('batch-sync-label').hidden = !item || item.kind !== 'multicam';
  $('batch-music-start').disabled = !item || item.kind !== 'multicam' || !$('batch-music').value;
  $('batch-submit').disabled = batchBusy || batchSubmitted || !item || (item.kind === 'multicam' && !$('batch-sync').checked);
}
function showBatches(batches) {
  const signature = JSON.stringify(batches); if ($('batch-history').dataset.signature === signature) return; $('batch-history').dataset.signature = signature;
  $('batch-history').replaceChildren();
  for (const batch of batches) {
    const card = document.createElement('article'); card.className = 'job';
    const title = document.createElement('h2'); title.textContent = `まとめて生成 ${batch.id.slice(0,6)}：完了 ${batch.completed}/${batch.total}本・失敗 ${batch.failed}本・停止 ${batch.stopped}本・待機/処理中 ${batch.pending}本`;
    const details = document.createElement('details'), summary = document.createElement('summary'); summary.textContent = '各動画の結果・失敗理由'; details.append(summary);
    for (const item of batch.items) {
      const row = document.createElement('p'); row.textContent = `${item.position}本目：${labels[item.status] || '状態を確認中'}${item.error ? '：'+item.error : ''}`; details.append(row);
      if (item.status === 'completed') {
        for (const [label,url] of [['MP4を保存',api.download(item.id)],['Premiere XMLを保存',api.xml(item.id)]]) { const a = document.createElement('a'); a.className = 'download'; a.textContent = `${item.position}本目 ${label}`; a.href = url; details.append(a); }
      }
    }
    card.append(title,details); $('batch-history').append(card);
  }
}
$('batch-open').addEventListener('click', async () => {
  $('batch-panel').hidden = false; batchOpened = true; $('batch-open').disabled = true;
  try {
    const [materials,templates,music,batches] = await Promise.all([api.materials(),api.templates(),api.music(),api.batches()]);
    if (!loggedIn) return; batchMaterials = materials;
    $('batch-material').replaceChildren(new Option(materials.length ? '使う保存素材を選ぶ' : '保存素材がありません',''));
    for (const item of materials) $('batch-material').append(new Option(`${item.kind === 'multicam' ? '3カメラ' : '1本'}：${item.name}`,item.id));
    $('batch-template').replaceChildren(new Option('使わない（通常のカット）',''));
    for (const template of templates) $('batch-template').append(new Option(`${template.name} / v${template.version}`,template.id));
    $('batch-music').replaceChildren(new Option('素材の音声（3カメラはCAM1）',''));
    for (const name of music) $('batch-music').append(new Option(name,name));
    showBatches(batches); batchControls();
  } catch (error) { $('batch-message').textContent = error.message; }
  finally { $('batch-open').disabled = false; }
});
$('batch-form').addEventListener('change', () => { if (!batchBusy) { batchIntent = ''; batchSubmitted = false; batchControls(); } });
$('batch-form').addEventListener('submit', async event => {
  event.preventDefault(); if (batchBusy || batchSubmitted) return;
  const item = batchMaterials.find(m => m.id === $('batch-material').value);
  if (!item || (item.kind === 'multicam' && !$('batch-sync').checked)) return;
  const count = Number($('batch-count').value), seconds = Number($('batch-seconds').value);
  if (!Number.isInteger(count) || count < 1 || count > 50) { $('batch-message').textContent = '本数は1〜50の整数で指定してください'; return; }
  if (!window.confirm(`${seconds}秒の動画を${count}本、未使用区間で順番に生成します。開始しますか？`)) return;
  if (!batchIntent) batchIntent = crypto.randomUUID().replaceAll('-','');
  const data = {material_id:item.id,request_id:batchIntent,count,seconds,music:$('batch-music').value || null,music_start_seconds:!$('batch-music-start').disabled ? Number($('batch-music-start').value) : 0,simultaneous:item.kind === 'multicam',template_id:$('batch-template').value || null};
  batchBusy = true; $('batch-fields').disabled = true; batchControls();
  try { const result = await api.createBatch(data); if (!loggedIn) return; batchSubmitted = true; $('batch-message').textContent = `${result.total}本を登録しました。処理状況は完成一覧で確認できます。`; showBatches([result]); location.hash = 'projects'; await refresh(); }
  catch (error) { $('batch-message').textContent = error.message + ' 自動では再送しません。一覧で登録結果を確認してください。'; }
  finally { batchBusy = false; $('batch-fields').disabled = false; batchControls(); }
});
async function refresh() {
  if (!loggedIn || refreshing) return; refreshing = true;
  try {
    const [status, allJobs] = await Promise.all([api.status(), api.jobs()]);
    const jobs = allJobs.filter(job => job.status !== 'material');
    if (!loggedIn) return;
    if (batchOpened || jobs.some(job => job.batch)) { const batches = await api.batches(); if (!loggedIn) return; showBatches(batches); }
    $('connection').textContent = status.worker_alive ? '● Macにつながっています・編集できます' : '○ Macにつながっています・編集処理は停止中です';
    $('project-count').textContent = `できあがり ${jobs.filter(j => j.status === 'completed').length} 本 →`;
    if (status.last_error) message(status.last_error);
    const signature = JSON.stringify(jobs);
    if ($('jobs').dataset.signature !== signature) {
      $('jobs').dataset.signature = signature; $('jobs').replaceChildren();
      if (!jobs.length) { const p = document.createElement('p'); p.textContent = 'まだ動画がありません。「編集する」からはじめましょう。'; $('jobs').append(p); }
      for (const job of jobs) {
        const card = document.createElement('article'); card.className = 'job';
        const h = document.createElement('h2'); h.textContent = (job.kind === 'multicam' ? '3本編集 · ' : '') + title(job);
        const state = document.createElement('p'); state.className = 'status'; state.textContent = labels[job.status] || '状態を確認しています'; card.append(h,state);
        if (job.batch) { const b = document.createElement('p'); b.textContent = `まとめて生成 ${job.batch.batch_index}/${job.batch.batch_count}本目`; card.append(b); }
        if (job.template) { const used = document.createElement('p'); used.className = 'note'; used.textContent = `使用テンプレート：${job.template.name} v${job.template.version}`; card.append(used); }
        if (job.error) { const detail = document.createElement('details'), summary = document.createElement('summary'), text = document.createElement('p'); summary.textContent = '詳しい状況を見る'; text.textContent = job.error; detail.append(summary,text); card.append(detail); }
        if (job.kind === 'multicam') {
          const syncButton = document.createElement('button'); syncButton.className = 'quiet'; syncButton.textContent = '同期の推定結果を確認';
          const info = document.createElement('div');
          syncButton.addEventListener('click', async () => {
            syncButton.disabled = true;
            try {
              const result = await api.sync(job.id); info.replaceChildren();
              for (const camera of result.cameras) {
                const p = document.createElement('p'); p.className = 'note';
                p.textContent = `${camera.id}：ずれ ${camera.offset_seconds.toFixed(3)}秒 / 相関 ${camera.confidence === null ? '基準カメラ' : camera.confidence.toFixed(3)} / 他候補 ${camera.competing_score === null ? 'なし' : camera.competing_score.toFixed(3)} / 丸め誤差 ${camera.quantization_error_ms.toFixed(2)}ms`;
                info.append(p);
              }
              const warning = document.createElement('p'); warning.className = 'note'; warning.textContent = result.warnings.join(' '); info.append(warning);
            } catch (error) { info.textContent = error.message; }
            finally { syncButton.disabled = false; }
          });
          card.append(syncButton, info);
        }
        if (job.status === 'completed') {
          const video = document.createElement('video'); video.controls = true; video.playsInline = true; video.preload = 'none'; video.src = api.preview(job.id); video.setAttribute('aria-label','できあがった動画');
          const link = document.createElement('a'); link.className = 'download'; link.href = api.download(job.id); link.textContent = 'スマホに保存（MP4）'; card.append(video,link);
          const save = document.createElement('details'), heading = document.createElement('summary'); heading.textContent = 'この編集をテンプレート保存';
          const name = document.createElement('input'); name.type = 'text'; name.maxLength = 80; name.placeholder = '例：L-Nzard DJ MIX V1'; name.setAttribute('aria-label', 'テンプレート名');
          const saveButton = document.createElement('button'); saveButton.textContent = '新しい版として保存';
          const saved = document.createElement('p'); saved.setAttribute('role', 'status');
          saveButton.addEventListener('click', async () => {
            if (!name.value.trim()) { saved.textContent = 'テンプレート名を入力してください。'; return; }
            saveButton.disabled = true;
            try { const result = await api.saveTemplate(job.id, name.value); saved.textContent = `${result.name} v${result.version} を保存しました。ズーム・テロップ・ドロップ映像演出は未対応です。`; await loadTemplates(); }
            catch (error) { saved.textContent = error.message; }
            finally { saveButton.disabled = false; }
          });
          save.append(heading, name, saveButton, saved); card.append(save);
          if (job.kind === 'multicam' || job.batch) { const xml = document.createElement('a'); xml.className = 'download'; xml.href = api.xml(job.id); xml.textContent = 'Premiere Pro用XMLを保存'; card.append(xml); }
        }
        $('jobs').append(card);
      }
    }
  } catch (error) { $('connection').textContent = '○ 接続を確認してください'; message(error.message); }
  finally { refreshing = false; }
}
document.querySelectorAll('[data-mode]').forEach(button => button.addEventListener('click', () => {
  mode = button.dataset.mode;
  document.querySelectorAll('[data-mode]').forEach(item => item.setAttribute('aria-pressed', String(item.dataset.mode === mode)));
  if (mode === 'reuse') $('source-mode').value = 'saved';
  sourcePanels();
  if ($('source-mode').value === 'saved') loadMaterials().catch(error => message(error.message));
  if (mode === 'usual') loadTemplates().then(() => $('template-select').focus()).catch(error => message(error.message));
  $('mode-title').textContent = mode === 'usual' ? '保存したテンプレートで、動画を1本編集' : '動画を1本選ぶ';
  $('mode-note').textContent = mode === 'usual' ? '保存済みの固定テンプレートを選択してください。未選択の場合は従来のMac設定で編集します。' : '現在Macに保存されている設定で編集します。';
}));
$('login-form').addEventListener('submit', async event => {
  event.preventDefault(); const token = $('token').value; $('token').value = ''; message();
  try { session(await api.login(token)); await refresh(); } catch (error) { message(error.message); }
});
$('file').addEventListener('change', () => { uploadId = ''; $('start').hidden = true; const f = $('file').files[0]; $('selected').textContent = f ? f.name : '動画はまだ選択されていません'; $('upload').disabled = !f || !!activeUpload; });
$('upload').addEventListener('click', async () => {
  const file = $('file').files[0]; if (!file || activeUpload || multicamBusy) return; message();
  if (file.size > maxBytes) { message('送れるサイズを超えています。短い動画を選んでください。'); return; }
  if (!/\.(mp4|mov)$/i.test(file.name)) { message('MP4かMOVの動画を選んでください。'); return; }
  $('upload').disabled = true; $('file').disabled = true; $('progress').hidden = false; $('progress').value = 0;
  activeUpload = api.upload(file, percent => { $('progress').value = percent; });
  try { const data = await activeUpload.promise; if (!loggedIn) return; uploadId = data.upload_id; $('start').hidden = false; message('送信できました。「編集をはじめる」を押してください。'); }
  catch (error) { message(error.message); }
  finally { activeUpload = null; $('upload').disabled = !loggedIn || !$('file').files[0]; $('file').disabled = false; $('progress').hidden = true; }
});
$('start').addEventListener('click', async () => {
  if (!uploadId || registering || multicamBusy) return; registering = true; $('start').disabled = true; $('template-select').disabled = true;
  try { await api.register(uploadId, $('template-select').value); uploadId = ''; $('start').hidden = true; message('編集を受け付けました。Macで順番に作ります。'); location.hash = 'projects'; await refresh(); }
  catch (error) { message(error.message); }
  finally { registering = false; $('start').disabled = false; $('template-select').disabled = false; }
});

function multicamReady() {
  $('multicam-start').disabled = multicamBusy || multicamSubmitted || !!activeUpload || !$('simultaneous').checked || !['cam1','cam2','cam3'].every(id => $(id).files[0]);
}
['cam1','cam2','cam3'].forEach((id, index) => $(id).addEventListener('change', () => { cameraUploads[index] = ''; multicamSubmitted = false; multicamReady(); }));
$('simultaneous').addEventListener('change', multicamReady);
$('multicam-start').addEventListener('click', async () => {
  if (multicamBusy || multicamSubmitted || activeUpload || !$('simultaneous').checked) return;
  const files = ['cam1','cam2','cam3'].map(id => $(id).files[0]);
  if (files.some(file => !file)) return;
  if (files.some(file => file.size > maxBytes || !/\.(mp4|mov)$/i.test(file.name))) { message('3本とも上限以内のMP4/MOVを選んでください。'); return; }
  const templateId = $('template-select').value;
  multicamBusy = true; multicamReady(); message(); $('multicam-progress').hidden = false;
  ['file','cam1','cam2','cam3','simultaneous','template-select'].forEach(id => { $(id).disabled = true; });
  document.querySelectorAll('[data-mode]').forEach(button => { button.disabled = true; });
  try {
    for (let i = 0; i < 3; i++) {
      if (cameraUploads[i]) continue;
      $('multicam-status').textContent = `CAM ${i + 1}を送っています（${i + 1}/3）`;
      activeUpload = api.upload(files[i], percent => { $('multicam-progress').value = (i + percent / 100) / 3 * 100; });
      const uploaded = await activeUpload.promise; activeUpload = null;
      if (!loggedIn) return;
      cameraUploads[i] = uploaded.upload_id;
    }
    $('multicam-status').textContent = '3本の編集を登録しています…';
    await api.multicam(cameraUploads, templateId);
    multicamSubmitted = true; $('multicam-status').textContent = '登録しました。同期が不確かな場合は停止し、理由を表示します。';
    message('3本編集を受け付けました。Macで同期・編集・書き出しを行います。'); location.hash = 'projects'; await refresh();
  } catch (error) { message(error.message + ' 一覧で登録結果を確認してください。自動で再送しません。'); $('multicam-status').textContent = '処理を続けられませんでした。表示された理由を確認してください。'; }
  finally {
    activeUpload = null; multicamBusy = false; $('multicam-progress').hidden = true;
    ['file','cam1','cam2','cam3','simultaneous','template-select'].forEach(id => { $(id).disabled = false; });
    document.querySelectorAll('[data-mode]').forEach(button => { button.disabled = false; }); multicamReady();
  }
});

$('refresh').addEventListener('click', refresh);
$('logout').addEventListener('click', async () => {
  try { if (activeUpload) activeUpload.abort(); await api.logout(); signedIn(false); $('file').value = ''; $('selected').textContent = '動画はまだ選択されていません'; $('upload').disabled = true; savedMaterials = []; savedIntent = ''; savedSubmitted = false; cameraUploads = ['', '', '']; multicamSubmitted = false; ['cam1','cam2','cam3'].forEach(id => { $(id).value = ''; }); $('simultaneous').checked = false; multicamReady(); message('ログアウトしました。'); }
  catch (error) { message(error.message); }
});
(async () => { try { session(await api.restore()); await refresh(); } catch { $('connection').textContent = '● ログインしてください'; } })();
setInterval(refresh, 5000);
if ('serviceWorker' in navigator && window.isSecureContext) navigator.serviceWorker.register('/mobile/sw.js', {scope:'/mobile/'}).catch(() => {});
