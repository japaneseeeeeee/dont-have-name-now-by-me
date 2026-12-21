export const dashboardHtml = String.raw`<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Flight Alert | 管理ダッシュボード</title>
<style>
:root{color-scheme:dark;--bg:#0b1220;--panel:#121e2d;--line:#263649;--text:#edf2fa;--muted:#a0b2c8;--green:#61d5a2;--blue:#88b8ff;--orange:#ffc379;--red:#ff8d94}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font-family:-apple-system,BlinkMacSystemFont,"Hiragino Sans","Noto Sans JP",sans-serif;font-size:14px;font-variant-numeric:tabular-nums}
header{border-bottom:1px solid var(--line);background:#0e1725;position:sticky;top:0;z-index:2}.header-inner{max-width:1320px;margin:auto;padding:14px 26px;display:flex;align-items:center;justify-content:space-between;gap:14px}
.brand{display:flex;align-items:center;gap:12px;font-weight:750;letter-spacing:.015em}.brand-mark{width:35px;height:35px;background:#183955;border:1px solid #315875;border-radius:10px;display:grid;place-items:center;color:#a8d3ff;font-size:19px}
.brand small{display:block;color:var(--muted);font-size:10px;font-weight:500;letter-spacing:.1em;margin-top:3px}
.toolbar{display:flex;align-items:center;gap:10px;color:var(--muted);font-size:12px}button{border:1px solid #405778;background:#17293b;color:var(--text);padding:9px 12px;border-radius:7px;font:inherit;cursor:pointer}button:hover{background:#24405a}button:disabled{opacity:.5;cursor:default}
main{max-width:1320px;margin:auto;padding:32px 26px 45px}.title-row{display:flex;align-items:flex-start;justify-content:space-between;gap:20px;margin-bottom:22px}
h1{font-size:27px;letter-spacing:-.02em;margin:0 0 8px}.subtitle{color:var(--muted);margin:0;font-size:13px;line-height:1.7}.pill{display:inline-flex;align-items:center;gap:8px;white-space:nowrap;border:1px solid var(--line);border-radius:999px;padding:8px 13px;background:#172437;font-size:12px;color:var(--muted)}
.dot{width:8px;height:8px;display:inline-block;border-radius:50%;background:currentColor;flex:none}.good{color:var(--green)}.warn{color:var(--orange)}.bad{color:var(--red)}.neutral{color:var(--muted)}
.notice{border:1px solid #59482b;background:#2a241a;color:#f2d4a2;border-radius:9px;padding:13px 16px;line-height:1.65;margin-bottom:18px;font-size:13px}.notice[hidden]{display:none}
.cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-bottom:20px}.card{background:var(--panel);border:1px solid var(--line);border-radius:11px;padding:17px 19px;min-width:0}.kpi-label{font-size:12px;color:var(--muted);margin-bottom:9px;display:flex;align-items:center;justify-content:space-between}.number{font-size:30px;font-weight:750;letter-spacing:-.045em;line-height:1.3}.number.compact{font-size:22px;letter-spacing:0}.caption{font-size:12px;color:var(--muted);margin-top:8px;line-height:1.55}
.meter{height:7px;background:#243247;border-radius:6px;margin-top:12px;overflow:hidden}.meter>span{display:block;height:100%;background:var(--blue);border-radius:6px;transition:width .25s}
.grid{display:grid;grid-template-columns:1.55fr 1fr;gap:16px;align-items:start;margin-bottom:17px}.panel{background:var(--panel);border:1px solid var(--line);border-radius:12px;overflow:hidden;min-width:0}.panel-header{padding:17px 19px;display:flex;align-items:center;justify-content:space-between;gap:12px;border-bottom:1px solid var(--line)}h2{font-size:16px;font-weight:700;margin:0}.panel-note{font-size:11px;color:var(--muted);margin:5px 0 0;line-height:1.5}.panel-body{padding:18px 19px}.status-list{display:grid;gap:0}.status-row{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:12px 0;border-bottom:1px solid var(--line)}.status-row:first-child{padding-top:0}.status-row:last-child{border:0;padding-bottom:0}.status-row b{display:block;font-size:13px}.status-row small{display:block;color:var(--muted);margin-top:4px;font-size:11px;line-height:1.4}.status-value{white-space:nowrap;text-align:right;font-size:12px}
.chart{height:180px;display:flex;align-items:flex-end;gap:14px;padding:12px 0 0;border-bottom:1px solid var(--line)}.chart-col{flex:1;min-width:0;display:flex;flex-direction:column;align-items:center;justify-content:flex-end;height:100%;gap:6px}.chart-stack{width:min(40px,83%);background:#2c4462;border-radius:5px 5px 0 0;overflow:hidden;display:flex;flex-direction:column-reverse;min-height:2px}.chart-worker{background:#73a6ee;min-height:0}.chart-action{background:#ad8ce2;min-height:0}.chart-mac{background:#4c769d;min-height:0}.chart-label{font-size:10px;color:var(--muted);padding:7px 0;white-space:nowrap}.chart-count{font-size:11px;color:var(--text)}.legend{display:flex;gap:16px;font-size:11px;color:var(--muted);margin-top:13px}.legend span{display:flex;align-items:center;gap:6px}.square{width:9px;height:9px;border-radius:2px}
.table-wrap{overflow:auto}table{width:100%;border-collapse:collapse;text-align:left;white-space:nowrap}th{color:var(--muted);font-size:11px;font-weight:550;background:#101b2a;padding:10px 16px;border-bottom:1px solid var(--line)}td{padding:11px 16px;border-bottom:1px solid #223144;font-size:12px}tr:last-child td{border-bottom:0}td:first-child{font-weight:650}td small{font-weight:400;color:var(--muted);display:block;margin-top:4px}.right{text-align:right}.empty{padding:22px;color:var(--muted);text-align:center;font-size:13px}.section{margin:17px 0}.foot{color:var(--muted);font-size:11px;line-height:1.7;margin-top:14px}
.auth{max-width:490px;margin:9vh auto;padding:28px;background:var(--panel);border:1px solid var(--line);border-radius:13px}.auth h1{font-size:23px}.auth p{color:var(--muted);line-height:1.85}.auth .steps{border-top:1px solid var(--line);margin-top:18px;padding-top:15px;color:var(--text)}
@media(max-width:900px){.cards{grid-template-columns:repeat(2,minmax(0,1fr))}.grid{grid-template-columns:1fr}.header-inner,main{padding-left:16px;padding-right:16px}h1{font-size:23px}.toolbar .time{display:none}.title-row{align-items:center}}
@media(max-width:440px){.header-inner{padding:12px}.brand-mark{width:30px;height:30px}.brand{font-size:13px}.toolbar{gap:5px}main{padding-top:22px}.title-row{align-items:flex-start;flex-wrap:wrap;gap:10px}.cards{gap:9px}.card{padding:13px}.number{font-size:26px}.number.compact{font-size:18px}.panel-header,.panel-body{padding:14px}.subtitle{font-size:12px}.chart{gap:8px}}
</style></head>
<body><header><div class="header-inner"><div class="brand"><div class="brand-mark">✈</div><div>Flight Alert<small>OPERATIONS CONTROL</small></div></div><div class="toolbar"><span id="header-time" class="time">—</span><button id="refresh" hidden>↻ 更新</button><button id="logout" hidden>退出</button></div></div></header>
<main id="auth" class="auth"><h1>管理者ダッシュボード</h1><p>Discordの管理者メニューから「管理サイトを開く」を選択してください。認証リンクは1時間有効です。</p><p id="auth-error" class="warn" hidden></p><div class="steps">一般コマンド → 管理者専用の設定 → 確認・ヘルプ → 管理サイトを開く</div></main>
<main id="dashboard" hidden>
<div class="title-row"><div><h1>システムの稼働状況</h1><p class="subtitle">通知処理・APIの使用状況・監視ルールをまとめて確認</p></div><div class="pill" id="health"><span class="dot"></span><span>確認中</span></div></div>
<div id="notice" class="notice" hidden></div>
<section class="cards">
<div class="card"><div class="kpi-label">自動監視 到着予定API <span id="budget-dot" class="dot neutral"></span></div><div id="budget" class="number">—</div><div class="meter"><span id="budget-bar" style="width:0%"></span></div><div id="budget-detail" class="caption">今日の自動照会</div></div>
<div class="card"><div class="kpi-label">本日のAPIリクエスト</div><div id="requests" class="number">—</div><div id="requests-detail" class="caption">Mac・Worker・Actions の計測値</div></div>
<div class="card"><div class="kpi-label">本日の航空機通知</div><div id="sent" class="number">—</div><div id="sent-detail" class="caption">送信成功・失敗・未処理</div></div>
<div class="card"><div class="kpi-label">監視中の登録機・ルール</div><div id="watchlist" class="number">—</div><div id="watchlist-detail" class="caption">サーバー登録機数</div></div>
</section>
<div class="grid"><section class="panel"><div class="panel-header"><div><h2>APIリクエストの推移</h2><p class="panel-note">直近7日間・日本時間</p></div><div class="pill">件数</div></div><div class="panel-body"><div id="chart" class="chart"></div><div class="legend"><span><i class="square" style="background:#4c769d"></i>Mac</span><span><i class="square" style="background:#73a6ee"></i>Cloudflare</span><span><i class="square" style="background:#ad8ce2"></i>Actions</span></div></div></section>
<section class="panel"><div class="panel-header"><h2>サービス・監視状態</h2></div><div class="panel-body status-list" id="services"></div></section></div>
<section class="panel section"><div class="panel-header"><div><h2>API別の利用状況</h2><p class="panel-note">アプリが計測した今日のリクエスト・応答状態</p></div><div class="pill" id="api-total">—</div></div><div class="table-wrap"><table><thead><tr><th>データサービス</th><th>実行元</th><th class="right">今日</th><th class="right">今月</th><th class="right">成功</th><th class="right">失敗</th><th class="right">429</th><th class="right">キャッシュ</th><th>最終応答</th></tr></thead><tbody id="apis"></tbody></table></div></section>
<div class="grid"><section class="panel"><div class="panel-header"><div><h2>現在の到着見込み</h2><p class="panel-note">登録ルールに一致し、現在位置と経路を照合できた便</p></div><span class="pill" id="arrival-count">—</span></div><div class="table-wrap"><table><thead><tr><th>便名・登録記号</th><th>空港</th><th>推定到着</th><th>判定</th></tr></thead><tbody id="arrivals"></tbody></table></div></section>
<section class="panel"><div class="panel-header"><div><h2>個人目的地通知の状態</h2><p class="panel-note">直近の監視結果</p></div></div><div class="panel-body status-list" id="checks"></div></section></div>
<section class="panel section"><div class="panel-header"><div><h2>空港到着予定キャッシュ</h2><p class="panel-note">取得済みデータの鮮度と件数</p></div></div><div class="table-wrap"><table><thead><tr><th>空港</th><th>取得時刻</th><th class="right">到着データ件数</th><th>状態</th></tr></thead><tbody id="snapshots"></tbody></table></div></section>
<p class="foot">API件数は計測機能の導入以降にこのアプリで記録した値です。提供元アカウント全体の請求・クレジット残高は提供元の管理画面をご確認ください。稼働状態は最新受信データの時刻を基準に表示します。</p>
</main>
<script>
const $=id=>document.getElementById(id), num=v=>Number(v||0).toLocaleString('ja-JP');
const clock=v=>v?new Date(v*1000).toLocaleString('ja-JP',{timeZone:'Asia/Tokyo',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}):'—';
const hhmm=v=>v?new Date(v*1000).toLocaleTimeString('ja-JP',{timeZone:'Asia/Tokyo',hour:'2-digit',minute:'2-digit',hour12:false}):'—';
const age=v=>v?Math.max(0,Math.floor(Date.now()/1000-v)):Infinity;
function ageText(v){const a=age(v);return !Number.isFinite(a)?'未確認':a<60?a+'秒前':a<3600?Math.floor(a/60)+'分前':Math.floor(a/3600)+'時間前'}
function set(id,value){$(id).textContent=value}
function el(tag,text,cls){const node=document.createElement(tag);if(text!==undefined)node.textContent=text;if(cls)node.className=cls;return node}
function sum(list,field){return (list||[]).reduce((n,row)=>n+Number(row[field]||0),0)}
function rowList(id,rows,columns){const table=$(id);table.replaceChildren();if(!rows.length){const tr=el('tr'),td=el('td','該当データなし','empty');td.colSpan=columns.length;tr.append(td);table.append(tr);return}
for(const item of rows){const tr=el('tr');for(const column of columns){const value=column(item),cell=el('td');if(Array.isArray(value)){cell.textContent=value[0];if(value[1])cell.append(el('small',value[1]))}else cell.textContent=value;tr.append(cell)}table.append(tr)}}
function statusGroup(id,rows){const box=$(id);box.replaceChildren();if(!rows.length){box.append(el('div','確認データなし','empty'));return}for(const row of rows){const line=el('div',undefined,'status-row'),left=el('div');left.append(el('b',row[0]),el('small',row[1]));const right=el('div',row[2],'status-value '+row[3]);line.append(left,right);box.append(line)}}
const statusLabels={sent:'通知済み',send_failed:'送信失敗',notified:'通知済みの便',confirming:'再確認中',schedule_limit:'到着予定API上限',schedule_failed:'予定データ取得失敗',airport_unconfirmed:'近接空港を確認中',route_unknown:'行き先未確認',other_destination:'目的空港以外',no_aircraft:'対象機なし',data_failed:'位置データ取得失敗',stale:'確認が遅延'};
function render(data){
 const m=data.mac||{},w=data.worker||{},aData=data.actions||{},mp=m.providers||[],wp=w.providers||[],ap=aData.providers||[],ev=m.events||{},last=m.last_events||{},b=m.arrival_budget||{};
 const stale=age(m.generated_at)>360,monitorStale=age(last.monitor_ok)>300,heartbeatStale=age(m.heartbeat)>180;
 const failed=mp.filter(x=>age(x.last_at)<600&&x.last_status&&(Number(x.last_status)>=500||[401,403,429].includes(Number(x.last_status))||x.last_status==='通信失敗')).length;
 const health=stale||monitorStale||heartbeatStale?'データ更新を確認':(failed?'一部APIに障害':'監視稼働中');
 $('health').replaceChildren(el('span',undefined,'dot '+(stale||monitorStale||heartbeatStale?'bad':failed?'warn':'good')),el('span',health));
 const issues=[];if(stale)issues.push('Macの最新データを受信できていません');if(monitorStale)issues.push('通常監視の成功記録を確認してください');if(heartbeatStale)issues.push('Botの生存確認が遅れています');if(Number(b.used)>=Number(b.limit||4))issues.push('自動の到着予定APIは本日の利用上限です');if(failed)issues.push('直近に応答エラーのあったデータ取得先があります');
 $('notice').hidden=!issues.length;$('notice').textContent=issues.join(' ／ ');
 set('header-time','更新 '+clock(data.server_time/1000));set('budget',b.limit!==undefined?num(b.used)+' / '+num(b.limit):'—');
 $('budget-bar').style.width=Math.min(100,100*Number(b.used||0)/(Number(b.limit)||4))+'%';$('budget-bar').style.background=Number(b.used)>=Number(b.limit||4)?'var(--orange)':'var(--blue)';$('budget-dot').className='dot '+(Number(b.used)>=Number(b.limit||4)?'warn':'good');
 set('budget-detail',b.date?'自動照会・'+b.date+' JST':'自動照会の集計待ち');
 set('requests',num(sum(mp,'attempts')+sum(wp,'attempts')+sum(ap,'attempts')));set('requests-detail','Mac '+num(sum(mp,'attempts'))+' / Worker '+num(sum(wp,'attempts'))+' / Actions '+num(sum(ap,'attempts')));
 const sent=Number(ev.server_notification_sent||0)+Number(ev.personal_notification_sent||0)+Number(ev.destination_notification_sent||0)+Number(ev.equipment_notification_sent||0);
 const fail=Number(ev.server_notification_failed||0)+Number(ev.personal_notification_failed||0)+Number(ev.destination_notification_failed||0)+Number(ev.equipment_notification_failed||0);
 set('sent',num(sent));set('sent-detail','失敗 '+num(fail)+'回 ／ 送信待ち '+num(m.pending_dms)+'件 ／ 更新 '+num(ev.destination_message_updated)+'件');
 set('watchlist',m.watchlist===undefined?'—':num(m.watchlist));set('watchlist-detail','個人目的地 '+num(m.destination_rules)+'件 ／ 機材 '+num(m.equipment_rules)+'件');
 statusGroup('services',[
 ['Discord Bot','最終生存確認 '+ageText(m.heartbeat),heartbeatStale?'要確認':'接続中',heartbeatStale?'bad':'good'],
 ['日本周辺・地方監視','最終成功 '+ageText(last.monitor_ok),monitorStale?'要確認':'正常',monitorStale?'bad':'good'],
 ['個人目的地監視','最終完了 '+ageText(last.destination_scan_ok),age(last.destination_scan_ok)>300?'要確認':'正常',age(last.destination_scan_ok)>300?'warn':'good'],
 ['機材通知監視','最終完了 '+ageText(last.equipment_scan_ok),age(last.equipment_scan_ok)>300?'要確認':'正常',age(last.equipment_scan_ok)>300?'warn':'good'],
 ['データ同期','受信 '+ageText(m.generated_at),stale?'遅延':'更新中',stale?'bad':'good'],
 ['サーバー登録リスト','同期確認 '+ageText(m.watchlist_sync?.last_success_at),m.watchlist_sync?.in_sync===true?'同期済み':m.watchlist_sync?.in_sync===false?'差分あり':'未確認',m.watchlist_sync?.in_sync===false?'warn':'neutral'],
 ['送信待ちDM', '再試行 '+num(m.pending_retries)+'件',num(m.pending_dms)+'件',m.pending_dms?'warn':'good']
 ]);
 const days=(w.days||m.days||[]), md=Object.fromEntries((m.days||[]).map(x=>[x.date,x])), ad=Object.fromEntries((aData.days||[]).map(x=>[x.date,x]));const chart=$('chart');chart.replaceChildren();
 const max=Math.max(1,...days.map(d=>Number(d.attempts||0)+Number(md[d.date]?.attempts||0)+Number(ad[d.date]?.attempts||0)));
 for(const d of days){const mac=Number(md[d.date]?.attempts||0),worker=Number(d.attempts||0),action=Number(ad[d.date]?.attempts||0),total=mac+worker+action;const col=el('div',undefined,'chart-col'),stack=el('div',undefined,'chart-stack');stack.style.height=Math.max(2,Math.round(total/max*133))+'px';const a=el('div',undefined,'chart-mac'),b=el('div',undefined,'chart-worker'),c=el('div',undefined,'chart-action');a.style.height=(total?100*mac/total:0)+'%';b.style.height=(total?100*worker/total:0)+'%';c.style.height=(total?100*action/total:0)+'%';stack.append(a,b,c);col.append(el('div',num(total),'chart-count'),stack,el('div',d.date.slice(5).replace('-','/'),'chart-label'));chart.append(col)}
 const providers=[...mp.map(x=>({...x,source:'Mac'})),...wp.map(x=>({...x,source:'Worker'})),...ap.map(x=>({...x,source:'Actions'}))].sort((a,b)=>b.attempts-a.attempts);
 set('api-total',num(providers.length)+'項目');rowList('apis',providers,[x=>x.name,x=>x.source,x=>num(x.attempts),x=>num(x.month_attempts),x=>num(x.success),x=>num(x.errors),x=>num(x.limited),x=>x.source==='Worker'?num(x.cache_hits):'—',x=>[x.last_status||'—',ageText(x.last_at)]]);
 const a=(m.arrivals||[]).filter(x=>age(x.observed_at)<900||x.status==='到着確認');set('arrival-count',num(a.length)+'便');rowList('arrivals',a,[x=>[x.flight,x.registration],x=>x.airport,x=>[hhmm(x.eta_at),x.distance_km===null?'—':num(x.distance_km)+' km'],x=>x.status]);
 statusGroup('checks',Object.entries(m.destination_checks||{}).map(([key,n])=>[statusLabels[key]||key,'ルール数',num(n)+'件',/failed|limit|stale|unknown/.test(key)?'warn':'neutral']));
 rowList('snapshots',m.arrival_snapshots||[],[x=>x.airport,x=>clock(x.fetched_at),x=>num(x.rows),x=>age(x.fetched_at)<3600?'新しい':age(x.fetched_at)<36000?'保存済み':'期限切れ']);
}
const fragment=new URLSearchParams(location.hash.slice(1)),access=fragment.get('access');if(access){sessionStorage.setItem('aircraft-admin-session',access);history.replaceState(null,'',location.pathname);}
let token=sessionStorage.getItem('aircraft-admin-session'), timer;
function showAuth(message){$('dashboard').hidden=true;$('auth').hidden=false;$('refresh').hidden=true;$('logout').hidden=true;if(message){$('auth-error').hidden=false;set('auth-error',message)}}
async function update(){if(!token){showAuth();return}try{const response=await fetch('/admin/api/status',{headers:{Authorization:'Bearer '+token},cache:'no-store'});if(response.status===401){sessionStorage.removeItem('aircraft-admin-session');token=null;showAuth('認証の有効期限が切れました。Discordから再度開いてください。');return}if(!response.ok)throw new Error('接続失敗');const data=await response.json();$('auth').hidden=true;$('dashboard').hidden=false;$('refresh').hidden=false;$('logout').hidden=false;render(data)}catch(err){if($('dashboard').hidden)showAuth('現在データを取得できません。少し待って更新してください。');else{$('notice').hidden=false;set('notice','最新の稼働データを取得できません。再接続します。')} }}
$('refresh').addEventListener('click',update);$('logout').addEventListener('click',()=>{sessionStorage.removeItem('aircraft-admin-session');token=null;clearInterval(timer);showAuth()});update();timer=setInterval(update,60000);
</script></body></html>`;
