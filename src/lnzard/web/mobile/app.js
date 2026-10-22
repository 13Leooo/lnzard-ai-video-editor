'use strict';
const $ = id => document.getElementById(id);
let csrf = '', maxBytes = 0, uploadId = '', refreshing = false, activeUpload = null;
const labels = {waiting:'待機中',analyzing:'音楽解析中',editing:'編集中',rendered:'動画出力済み',exporting:'XML出力中',finalizing:'保存中',completed:'完成',failed:'失敗',synchronizing:'同期解析中',awaiting_sync:'同期確認待ち'};
function route(){
  const view=['editor','projects'].includes(location.hash.slice(1))?location.hash.slice(1):'home';
  document.querySelectorAll('[data-view]').forEach(el=>{el.hidden=el.dataset.view!==view;});
  document.querySelectorAll('.studio-nav a').forEach(a=>{if(a.hash==='#'+view)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');});
  document.title=(view==='home'?'L-Nzard Studio':view==='editor'?'AI VIDEO EDITOR':'MY PROJECTS')+' · L-Nzard';
}
window.addEventListener('hashchange',()=>{route();window.scrollTo(0,0);});route();
function message(text='') {$('message').textContent=text;}
function signedIn(value) {$('login').hidden=value;$('workspace').hidden=!value;if(!value){csrf='';$('jobs').replaceChildren();$('jobs').dataset.signature='';}}
async function api(path, options={}) {
  const response = await fetch(path, {credentials:'same-origin',cache:'no-store',...options,headers:{'X-LNzard-Token':csrf,...options.headers}});
  if(response.status===401){signedIn(false);throw new Error('ログインしてください');}
  if(!response.ok){let detail='通信に失敗しました';try{detail=(await response.json()).detail || detail;}catch{}throw new Error(typeof detail==='string'?detail:'要求を確認してください');}
  return response.json();
}
function session(data){csrf=data.csrf_token;maxBytes=data.max_upload_bytes;$('limit').textContent=`上限 ${(maxBytes/1024**3).toFixed(2)} GiB · MP4 / MOV`;signedIn(true);}
async function refresh(){
  if(!csrf || refreshing)return;refreshing=true;
  try{
    const [status,jobs]=await Promise.all([api('/mobile/api/status'),api('/mobile/api/jobs')]);
    $('project-count').textContent=`${jobs.length} 件のジョブ`;
    $('connection').textContent=status.worker_alive?'● Mac接続済み · 編集エンジン稼働中':'○ Mac接続済み · 編集エンジン停止中';
    if(status.last_error)message(status.last_error);
    // Keep existing players intact while polling so playback is not interrupted.
    const signature=JSON.stringify(jobs);
    if($('jobs').dataset.signature!==signature){
      $('jobs').dataset.signature=signature;$('jobs').replaceChildren();
      if(!jobs.length){const p=document.createElement('p');p.textContent='最初の動画をアップロードしましょう。';$('jobs').append(p);}
      for(const job of jobs){
        const card=document.createElement('article');card.className='job';
        const title=document.createElement('h3');title.textContent=`EDIT / ${job.id.slice(0,8)}`;
        const state=document.createElement('div');state.className='status';state.textContent=`${labels[job.status]||job.status} · ${job.stage}`;card.append(title,state);
        if(job.status==='awaiting_sync'){const a=document.createElement('a');a.className='download';a.href='/mobile/multicam#multicam-panel';a.textContent='同期結果を既存画面で確認';card.append(a);}
        if(job.error){const p=document.createElement('p');p.className='error';p.textContent=job.error;card.append(p);}
        if(job.status==='completed'){
          const v=document.createElement('video');v.controls=true;v.playsInline=true;v.preload='none';v.src=`/mobile/api/jobs/${job.id}/preview`;v.setAttribute('aria-label','完成動画プレビュー');
          const a=document.createElement('a');a.className='download';a.href=`/mobile/api/jobs/${job.id}/download`;a.textContent='MP4をダウンロード';card.append(v,a);
        }
        $('jobs').append(card);
      }
    }
  }catch(error){$('connection').textContent='○ 接続を確認してください';message(error.message);}finally{refreshing=false;}
}
$('login-form').addEventListener('submit',async event=>{
  event.preventDefault();const input=$('token');const token=input.value;input.value='';message();
  try{session(await api('/mobile/api/login',{method:'POST',headers:{'Content-Type':'application/json','X-LNzard-Login':'1'},body:JSON.stringify({token})}));await refresh();}catch(error){message(error.message);}
});
$('file').addEventListener('change',()=>{uploadId='';$('start').hidden=true;const f=$('file').files[0];$('selected').textContent=f?f.name:'動画はまだ選択されていません';$('upload').disabled=!f || !!activeUpload;});
$('upload').addEventListener('click',()=>{
  const file=$('file').files[0];if(!file || activeUpload)return;message();
  if(file.size>maxBytes){message('ファイルサイズが上限を超えています');return;}
  if(!/\.(mp4|mov)$/i.test(file.name)){message('MP4/MOVを選択してください');return;}
  const xhr=activeUpload=new XMLHttpRequest();$('upload').disabled=true;$('file').disabled=true;$('progress').hidden=false;$('progress').value=0;
  xhr.open('POST','/mobile/api/uploads');xhr.setRequestHeader('X-LNzard-Token',csrf);xhr.setRequestHeader('X-Upload-Name',encodeURIComponent(file.name));xhr.setRequestHeader('Content-Type',file.type || 'application/octet-stream');
  xhr.upload.onprogress=e=>{if(e.lengthComputable)$('progress').value=e.loaded/e.total*100;};
  xhr.onload=()=>{try{const data=JSON.parse(xhr.responseText);if(xhr.status!==201)throw new Error(data.detail || 'アップロードに失敗しました');uploadId=data.upload_id;$('start').hidden=false;message('送信完了。AI編集を開始できます。');}catch(error){if(xhr.status===401)signedIn(false);message(error.message);}};
  xhr.onerror=()=>message('接続が切れました。再送信してください');xhr.onloadend=()=>{activeUpload=null;$('upload').disabled=false;$('file').disabled=false;$('progress').hidden=true;};xhr.send(file);
});
$('start').addEventListener('click',async()=>{if(!uploadId)return;$('start').disabled=true;try{await api(`/mobile/api/uploads/${uploadId}/jobs`,{method:'POST'});$('start').hidden=true;message('編集を登録しました。Macで順番に処理します。');location.hash='projects';await refresh();}catch(error){message(error.message);}finally{$('start').disabled=false;}});
$('refresh').addEventListener('click',refresh);
$('logout').addEventListener('click',async()=>{try{if(activeUpload)activeUpload.abort();await api('/mobile/api/logout',{method:'POST'});signedIn(false);$('jobs').dataset.signature='';uploadId='';$('start').hidden=true;message('ログアウトしました');}catch(error){message(error.message);}});
(async()=>{try{session(await api('/mobile/api/session'));await refresh();}catch{$('connection').textContent='● Macに接続 · ログイン待ち';}})();
setInterval(refresh,5000);
if('serviceWorker' in navigator && window.isSecureContext)navigator.serviceWorker.register('/mobile/sw.js',{scope:'/mobile/'}).catch(()=>{});
