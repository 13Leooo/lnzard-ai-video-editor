// Same-origin UI/API boundary. No rendering, settings changes or processing commands here.
let csrf = '';
let expired = () => {};
async function request(path, options = {}) {
  const response = await fetch(path, {credentials:'same-origin', cache:'no-store', ...options,
    headers:{'X-LNzard-Token':csrf, ...options.headers}});
  if (response.status === 401) { expired(); throw new Error('接続が切れました。もう一度ログインしてください。'); }
  if (!response.ok) {
    let detail = '通信に失敗しました。接続を確認してください。';
    try { const data = await response.json(); if (typeof data.detail === 'string') detail = data.detail; } catch {}
    throw new Error(detail);
  }
  return response.json();
}
export const StudioAPI = {
  onExpired(fn) { expired = fn; },
  clear() { csrf = ''; },
  async restore() { const data = await request('/mobile/api/session'); csrf = data.csrf_token; return data; },
  async login(token) {
    const data = await request('/mobile/api/login', {method:'POST', headers:{'Content-Type':'application/json','X-LNzard-Login':'1'}, body:JSON.stringify({token})});
    csrf = data.csrf_token; return data;
  },
  async logout() { await request('/mobile/api/logout', {method:'POST'}); csrf = ''; },
  status: () => request('/mobile/api/status'),
  jobs: () => request('/mobile/api/jobs'),
  batches: () => request('/mobile/api/batches'),
  createBatch: data => request('/mobile/api/batches', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)}),
  music: () => request('/mobile/api/music'),
  materials: () => request('/mobile/api/materials'),
  savedEdit: (material_id, request_id, template_id='', simultaneous=false) => request('/mobile/api/reuse', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({material_id,request_id,simultaneous,...(template_id ? {template_id} : {})})}),
  templates: () => request('/mobile/api/templates'),
  saveTemplate: (id, name) => request(`/mobile/api/jobs/${encodeURIComponent(id)}/templates`, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({name})}),
  multicam: (upload_ids, template_id='') => request('/mobile/api/multicam', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({upload_ids, simultaneous:true, smart_reuse:true, ...(template_id ? {template_id} : {})})}),
  sync: id => request(`/mobile/api/jobs/${encodeURIComponent(id)}/sync`),
  xml: id => `/mobile/api/jobs/${encodeURIComponent(id)}/xml`,
  register: (id, template_id='') => request(`/mobile/api/uploads/${encodeURIComponent(id)}/jobs?smart_reuse=true${template_id ? '&template_id=' + encodeURIComponent(template_id) : ''}`, {method:'POST'}),
  async reedit(id) {
    // Local PC and private mobile sessions have different CSRF tokens. Reuse each API's
    // existing session endpoint rather than weakening either authentication policy.
    const session = await request('/api/session');
    return request(`/api/jobs/${encodeURIComponent(id)}/reedit`, {method:'POST', headers:{'X-LNzard-Token':session.csrf_token}});
  },
  preview: id => `/mobile/api/jobs/${encodeURIComponent(id)}/preview`,
  download: id => `/mobile/api/jobs/${encodeURIComponent(id)}/download`,
  upload(file, progress) {
    const xhr = new XMLHttpRequest();
    const promise = new Promise((resolve, reject) => {
      xhr.open('POST','/mobile/api/uploads');
      xhr.setRequestHeader('X-LNzard-Token',csrf);
      xhr.setRequestHeader('X-Upload-Name',encodeURIComponent(file.name));
      xhr.setRequestHeader('Content-Type',file.type || 'application/octet-stream');
      xhr.upload.onprogress = e => { if (e.lengthComputable) progress(e.loaded / e.total * 100); };
      xhr.onload = () => {
        if (xhr.status === 401) expired();
        try { const data = JSON.parse(xhr.responseText); if (xhr.status !== 201) throw new Error(data.detail || '動画を送れませんでした。'); resolve(data); }
        catch (error) { reject(error); }
      };
      xhr.onerror = () => reject(new Error('送信結果を確認できません。接続を確認してください。'));
      xhr.onabort = () => reject(new Error('動画の送信を中止しました。'));
      xhr.send(file);
    });
    return {promise, abort:() => xhr.abort()};
  }
};
