'use strict';
const $=id=>document.getElementById(id);
let token='';
async function api(path,body){const r=await fetch(path,{credentials:'same-origin',cache:'no-store',method:body?'POST':'GET',headers:body?{'Content-Type':'application/json','x-lnzard-token':token}:{},body:body?JSON.stringify(body):undefined});const data=await r.json();if(r.status===401)throw Error('セッションが切れています。統合ホームでログインしてください。');if(!r.ok)throw Error(typeof data.detail==='string'?data.detail:JSON.stringify(data.detail));return data;}
function show(data){
  $('report').textContent=JSON.stringify(data,null,2);
  if(data.video){
    const value=v=>v==null?'不明':v;
    const ratio=data.music_cut_relation.beat_match_ratio;
    const text=data.text;
    $('summary').textContent=[
      `長さ ${data.source.duration_seconds.toFixed(2)}秒 / ${data.source.width}×${data.source.height} / FPS ${data.source.source_fps}`,
      `推定カット ${data.video.cuts_seconds.length}回 / 平均 ${data.video.average_cut_seconds.toFixed(2)}秒 / 最短 ${data.video.min_cut_seconds.toFixed(2)}秒 / 最長 ${data.video.max_cut_seconds.toFixed(2)}秒`,
      `冒頭3秒のカット：${data.video.opening_cuts_seconds.join(', ')||'検出なし'}`,
      `BPM ${value(data.audio.bpm)} / ビート一致 ${ratio==null?'不明':(ratio*100).toFixed(1)+'%'} / ドロップ候補 ${data.audio.status==='ok'?(data.audio.drops||[]).length+'件':'不明'}`,
      `文字情報：${text.method==='unknown'?'未確認':text.annotations.length+'件（手動）'} / 冒頭の文字：${text.in_opening==null?'不明':text.in_opening?'あり':'なし'}`,
      `投稿成績：再生 ${value(data.metadata.views)} / いいね ${value(data.metadata.likes)}`,
      `信頼度 ${data.confidence.level}。観測された特徴であり、人気の原因は断定しません。`,
      ...data.warnings
    ].join('\n');
  }else if(data.rows){
    $('summary').textContent=[`比較対象 ${data.sample_count}本 / 信頼度 ${data.confidence}`, ...data.rows.map(r=>`${r.reference_id.slice(0,8)}：${r.duration_seconds.toFixed(1)}秒、平均カット ${r.average_cut_seconds.toFixed(2)}秒、いいね率 ${r.like_rate==null?'不明':(r.like_rate*100).toFixed(1)+'%'}`),...data.caveats].join('\n');
  }else{
    $('summary').textContent='編集スタイル：尺・目標カット間隔のみ、CLIで明示指定した場合に適用します。その他の項目は将来用です。';
  }
}
async function refresh(){const data=await api('/api/viral');$('folder').textContent=data.reference_folder;$('filename').replaceChildren();for(const file of data.files){const o=document.createElement('option');o.textContent=file;o.value=file;$('filename').append(o);}$('reports').replaceChildren();for(const r of data.reports){const row=document.createElement('label');const checkbox=document.createElement('input');checkbox.type='checkbox';checkbox.value=r.id;checkbox.disabled=r.status!=='completed';const text=document.createElement('span');text.textContent=`${r.source.split('/').pop()} — ${r.status}${r.error?'：'+r.error:''}`;row.append(checkbox,text);if(r.status==='completed'){const b=document.createElement('button');b.textContent='レポート';b.onclick=()=>run(async()=>show(await api('/api/viral/'+r.id)));row.append(b);}$('reports').append(row);}}
async function run(task){try{await task();}catch(e){$('message').textContent=e.message;}}
$('refresh').onclick=()=>run(refresh);
$('analyze').onsubmit=e=>{e.preventDefault();run(async()=>{const b=e.target.querySelector('button[type=submit]');b.disabled=true;$('message').textContent='解析中です。この画面を開いたままお待ちください。';try{const data=await api('/api/viral/analyze',{filename:$('filename').value,metadata:JSON.parse($('metadata').value||'{}'),text_annotations:$('annotations').value.trim()?JSON.parse($('annotations').value):null});show(data.report);$('message').textContent=data.report.cache_reused?'保存済み解析を再利用しました。':'解析を保存しました。';await refresh();}finally{b.disabled=false;}});};
function selected(){return [...$('reports').querySelectorAll('input:checked')].map(x=>x.value);}
$('compare').onclick=()=>run(async()=>show(await api('/api/viral/compare',{ids:selected()})));
$('style').onclick=()=>run(async()=>{const data=await api('/api/viral/style',{ids:selected()});show(data);const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download='editing_style.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);$('message').textContent='編集スタイルを保存しました。自動編集への適用はCLIで明示指定してください。';});
run(async()=>{token=(await api('/api/session')).csrf_token;await refresh();});
