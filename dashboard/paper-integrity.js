/* Read-only persona monitor shared by the classic and React dashboards. */
(() => {
  'use strict';
  let data = window.DASH_DATA || null, stamp = '', filter = 'all', query = '', busy = false, operations = null, operationsFailed = false;
  const esc = v => String(v == null ? '—' : v).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const number = (v, suffix = '') => typeof v === 'number' && Number.isFinite(v) ? v.toFixed(2) + suffix : '—';
  const labels = {all:'전체', attention:'확인 필요', ok:'정상 관측', unknown:'관측 대기', legacy:'이전 기록'};
  const reasons = {missing_valuation:'자산 평가 없음', stale_valuation:'자산 평가 지연', missing_session_valuation:'거래일 평가 누락', missing_scheduled_run:'예약 실행 누락', missing_intraday_run:'장중 실행 없음', stale_intraday_run:'장중 실행 지연', halted:'매매 정지', run_error:'실행 오류', run_crash:'실행 중단', run_partial:'부분 체결', run_expired:'집행 시점 경과', run_halted:'매매 정지', run_tripped:'위험 한도 도달', persistence_discrepancy:'장부 불일치', incomplete_event_journal:'거래 기록 불완전', invalid_valuation:'유효하지 않은 평가', invalid_intraday_timestamp:'장중 기록 시각 오류', unreadable_guard_state:'위험 제한 상태 확인 불가', notification_delivery_failed:'알림 전송 실패'};
  const reasonText = value => String(value || '관측 대기').split(';').map(part => {
    const [key, ...detail] = part.split(':');
    return (reasons[key] || key) + (detail.length ? ': ' + detail.join(':') : '');
  }).join(' · ');
  const status = p => p.health?.status === 'attention' || p.halted || p.health?.reconcile_ok === false ? 'attention' : p.health?.status === 'legacy' || p.experiment_id === 'legacy' ? 'legacy' : p.health?.status === 'ok' ? 'ok' : 'unknown';
  const dateText = value => { const d = new Date(value); return value && !Number.isNaN(d.valueOf()) ? d.toLocaleString('ko-KR', {month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'}) : '아직 관측되지 않음'; };
  function readinessHtml(readiness, list) {
    return `<div class="pi-readiness">${readiness.map(r=>`<details><summary><b>${esc(list.find(p=>p.name===r.name)?.label||r.name)}</b><span class="pi-badge ${r.eligible?'pi-ok':''}">${r.eligible?'짝 비교 가능':'비교 대기'}</span></summary><ul>${(r.checks||[]).map(c=>`<li><span>${c.ok===true?'충족':c.ok===false?'미충족':'미확인'}</span><div><b>${esc(c.label)}</b><p class="pi-caption">${esc(c.detail)}</p></div></li>`).join('')}</ul><p class="pi-caption">수수료 기록: ${r.fees_complete===true?'완전':r.fees_complete===false?'불완전':'미확인'} · 참고 정보</p></details>`).join('')}</div>`;
  }
  const opsTime=(value,zone)=>!value?'기록 없음':zone==='host_local_unknown'?`${esc(value)} (서버 현지 시각·시간대 미기록)`:esc(dateText(value));
  function renderOperations(panel) {
    const summary=panel.querySelector('.pi-ops-summary'), body=panel.querySelector('.pi-ops-body'), events=panel.querySelector('.pi-events');
    if(!operations){summary.textContent=operationsFailed?'상태 조회 실패':'확인 중…';body.textContent='배포·서비스 정보를 아직 받지 못했습니다.';events.textContent='운영 기록을 아직 받지 못했습니다.';return;}
    const d=operations.dashboard||{}, dep=operations.deployment||{};
    const states={unknown:'기록 없음',ok:'성공 기록',attention:'확인 필요',updating:'갱신 진행 중',success:'완료',failed:'실패',error:'오류',deferred:'실행 중인 봇으로 갱신 대기',pending:'대기',halted:'중단',stale:'관측 지연'};
    summary.textContent=operationsFailed?'조회 실패 · 마지막 기록':d.restart_required?'서버 재시작 필요':dep.status==='error'?'자동 갱신 오류':dep.stale?'자동 갱신 관측 지연':d.update_available?'갱신할 코드 있음':dep.status==='ok'?'최근 가져오기 성공':states[dep.status]||dep.status||'상태 미확인';
    const fact=(label,value)=>`<div><dt>${label}</dt><dd>${value}</dd></div>`;
    body.innerHTML=`<p class="pi-caption">조회 시각 ${opsTime(operations.as_of)} · 서버 응답 확인은 매매 서비스 가동 확인과 다릅니다.</p><dl class="pi-facts">${fact('대시보드 서버',d.status==='responding'?'응답 확인':'미확인')}${fact('서버 시작',opsTime(d.started_at))}${fact('실행 중인 커밋',esc(d.startup_commit?.slice(0,12)))}${fact('디스크 커밋',esc(d.disk_commit?.slice(0,12)))}${fact('마지막으로 가져온 원격 커밋',esc(d.origin_commit?.slice(0,12)))}${fact('자동 갱신 마지막 확인',opsTime(dep.last_check_at,dep.last_check_timezone))}${fact('마지막 재시작 보고',opsTime(dep.last_restart_reported_at,dep.last_restart_reported_timezone))}${fact('마지막 배포 이벤트',opsTime(dep.last_event_at,dep.last_event_timezone))}${fact('배포 이벤트 결과',esc(states[dep.last_event_status]||dep.last_event_status||'미확인'))}</dl><p class="pi-caption">원격 커밋은 서버가 마지막으로 가져온 기록입니다. GitHub 현재 버전과 다를 수 있습니다.</p>`;
    if(operations.valuations) body.innerHTML+=`<details class="pi-valuation-diagnostics"><summary>계좌 평가 진단</summary>${operations.valuations.map(v=>`<dl class="pi-facts"><div><dt>페르소나</dt><dd>${esc(v.persona)}</dd></div><div><dt>평가 대상 거래일</dt><dd>${esc(v.session)}</dd></div><div><dt>실험 시작 시각</dt><dd>${esc(v.epoch_start)}</dd></div><div><dt>평가 기록 시각</dt><dd>${esc(v.ts)}</dd></div><div class="pi-experiment"><dt>quality.reason</dt><dd>${esc(v.quality?.reason??v.source_status)}${v.reason_redacted?' (인증값 가림)':''}${v.reason_truncated?' (긴 사유 일부 표시)':''}</dd></div></dl>`).join('')}</details>`;
    const sourceLabels={deployment:'배포',run:'실행',valuation:'자산 평가',health:'상태 관측'};
    const eventList=operations.events||[];
    const incomplete=(operations.sources||[]).filter(s=>s.status!=='ok');
    const eventHtml=items=>`<ol>${items.map(e=>`<li><time>${opsTime(e.timestamp,e.timezone)}</time><div><b>${esc(e.persona||sourceLabels[e.source]||'운영')} · ${esc(e.message||e.code||e.status)}</b><span class="pi-caption">${esc(sourceLabels[e.source]||e.source)}</span></div></li>`).join('')}</ol>`;
    const known=eventList.filter(e=>e.timezone!=='host_local_unknown'), unknown=eventList.filter(e=>e.timezone==='host_local_unknown');
    events.innerHTML=`<p class="pi-caption">최근 기록 중 시간대 확인 40건·시간대 미기록 10건을 나누어 표시합니다.${operationsFailed?' 최신 조회 실패 · 마지막 기록 표시.':''}</p>${incomplete.length?`<p class="pi-caption">일부 기록이 없거나 읽을 수 없습니다 (${incomplete.length}개 출처). 기록 부재는 정상 작동을 뜻하지 않습니다.</p>`:''}${known.length?eventHtml(known):''}${unknown.length?`<p class="pi-caption">서버 현지 시각 기록 · 위 기록과 절대 시각 비교 불가</p>${eventHtml(unknown)}`:''}${!eventList.length?'<p class="pi-caption">표시할 운영 이벤트가 없습니다.</p>':''}`;

  }
  function applyFilter(panel) {
    let visible = 0;
    panel.querySelectorAll('.pi-persona').forEach(row => {
      row.hidden = !(filter === 'all' || row.dataset.state === filter) || !row.dataset.search.includes(query.toLocaleLowerCase().trim());
      if (!row.hidden) visible++;
    });
    panel.querySelectorAll('[data-filter]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.filter === filter)));
    panel.querySelector('.pi-results').textContent = `${labels[filter]} · ${visible}개 표시`;
    panel.querySelector('.pi-empty').hidden = visible !== 0;
  }
  function mount(host) {
    const panel = document.createElement('section');
    panel.id = 'paper-integrity';
    panel.setAttribute('aria-labelledby', 'pi-title');
    panel.innerHTML = `<header class="pi-header"><div><p class="pi-eyebrow">모의매매 · 실험 관측</p><h2 id="pi-title">페르소나 모니터</h2><p class="pi-caption pi-observed"></p></div><button type="button" class="pi-refresh" aria-label="페르소나 상태 새로고침">상태 새로고침 <span aria-hidden="true">↻</span></button></header><p class="pi-connection" role="status" hidden></p><details class="pi-operations"><summary>배포·서비스 <span class="pi-ops-summary">확인 중…</span></summary><div class="pi-ops-body"></div></details><div class="pi-totals"></div><div class="pi-toolbar"><div class="pi-segments" role="group" aria-label="페르소나 상태 필터">${Object.entries(labels).map(([key,label])=>`<button type="button" data-filter="${key}" aria-pressed="false">${label}</button>`).join('')}</div><label class="pi-search"><span aria-hidden="true">⌕</span><input type="search" placeholder="페르소나 검색" aria-label="페르소나 이름 또는 실험 ID 검색"></label></div><p class="pi-results" role="status" aria-live="polite"></p><div class="pi-list"></div><p class="pi-empty" hidden>조건에 맞는 페르소나가 없습니다. 검색어나 상태 필터를 바꿔보세요.</p><details class="pi-timeline"><summary>운영 이벤트 <span class="pi-caption">최근 기록</span></summary><div class="pi-events"></div></details><details class="pi-comparison"><summary>공통 기간 비교 <span class="pi-period"></span></summary><div class="pi-comparison-body"></div></details>`;
    panel.querySelector('input').value = query;
    panel.addEventListener('input', e => {if (e.target.matches('input')) {query=e.target.value;applyFilter(panel);}});
    panel.addEventListener('click', e => {const button=e.target.closest('[data-filter]');if(button){filter=button.dataset.filter;applyFilter(panel);}});
    panel.querySelector('.pi-refresh').addEventListener('click', refresh);
    if(host.id==='pg-persona') host.append(panel); else host.prepend(panel);
    stamp = '';
    return panel;
  }
  function render() {
    const host = document.querySelector('[data-page="paper"], [data-page="persona"]');
    if (!host) return;
    const panel = host.querySelector('#paper-integrity') || mount(host);
    renderOperations(panel);
    const paper = data?.paper || {}, health = paper.health || {};
    const healthByName = new Map((health.personas || []).map(h=>[h.name,h]));
    const list = (paper.personas || []).map(p=>({...p,health:healthByName.get(p.name)||p.health||{}}));
    (paper.roster || []).forEach(r=>{
      if(!list.some(p=>p.name===r.name)) list.push({name:r.name,label:r.label,stats:{},
        initial_balance:r.initial_balance, pending_experiment_id:r.initial_balance?.experiment_id||healthByName.get(r.name)?.experiment_id,
        health:{...(healthByName.get(r.name)||{}),status:healthByName.get(r.name)?.status==='attention'?'attention':'unknown',reason:r.reason}});
    });
    healthByName.forEach((h,name)=>{if(!list.some(p=>p.name===name)) list.push({name,health:h,experiment_id:h.experiment_id});});
    list.sort((a,b)=>Number(status(b)==='attention')-Number(status(a)==='attention'));
    const comparison = paper.comparison || {};
    const next = JSON.stringify([list,health.as_of,comparison]);
    if (stamp === next) return;
    stamp = next;
    const counts = Object.fromEntries(Object.keys(labels).map(k=>[k,k==='all'?list.length:list.filter(p=>status(p)===k).length]));
    panel.querySelector('.pi-observed').textContent = `감시 기록 · ${dateText(health.as_of)}`;
    panel.querySelector('.pi-totals').innerHTML = ['all','attention','ok','legacy'].map(k=>`<button type="button" class="pi-total pi-${k}" data-filter="${k}" aria-pressed="false"><span>${k==='all'?'전체 페르소나':labels[k]}</span><strong>${counts[k]}<small>개</small></strong></button>`).join('');
    const opened = new Set([...panel.querySelectorAll('.pi-persona[open]')].map(r=>r.dataset.name));
    panel.querySelector('.pi-list').innerHTML = list.map(p=>{
      const h=p.health||{}, s=status(p), stats=p.stats||{}, why=p.halted?'매매가 정지되어 있습니다.':reasonText(h.reason || (s==='ok'?'최근 감시에서 이상 없음':null));
      return `<details class="pi-persona" data-name="${esc(p.name)}" data-state="${s}" data-search="${esc([p.name,p.label,p.experiment_id,why].join(' ').toLocaleLowerCase())}" ${opened.has(p.name)?'open':''}><summary><span class="pi-identity"><b>${esc(p.label||p.name)}</b><span class="pi-caption">${esc(why)}</span></span><span class="pi-mdd"><small>전체 MDD</small><b>${number(stats.mdd,'%')}</b></span><span class="pi-badge pi-${s}">${labels[s]}</span><span class="pi-chevron" aria-hidden="true">›</span></summary><dl class="pi-facts">${p.initial_balance?`<div><dt>초기 현금 · 성과 집계 제외</dt><dd>${number(p.initial_balance.cash,' USD')}</dd></div>`:''}<div><dt>최근 평가 세션</dt><dd>${esc(h.last_session)}</dd></div><div><dt>호가 나이</dt><dd>${number(h.quote_age_seconds,'초')}</dd></div><div><dt>장부 대사</dt><dd>${h.reconcile_ok===true?'일치':h.reconcile_ok===false?'불일치':'미확인'}</dd></div><div><dt>수수료 기록</dt><dd>${stats.fees_complete===true?'완전':stats.fees_complete===false?'불완전':'미확인'}</dd></div><div class="pi-experiment"><dt>실험 ID</dt><dd>${esc(p.experiment_id||p.pending_experiment_id||'미확인')}</dd></div></dl></details>`;
    }).join('');
    panel.querySelector('.pi-period').textContent = `${comparison.first||'—'} ~ ${comparison.last||'—'}`;
    const cell=v=>`<td>${v}</td>`;
    panel.querySelector('.pi-comparison-body').innerHTML = `<p class="pi-caption">동일 집행 조건의 짝 비교가 가능한 경우에만 전략 효과를 해석하세요. 이전 기록과 새 실험을 합치지 않습니다.</p>${readinessHtml(comparison.readiness || [], list)}${comparison.reason?`<p>${esc(comparison.reason)}</p>`:''}${comparison.rows?.length?`<div class="pi-table-scroll" role="region" aria-label="공통 기간 성과 비교 표" tabindex="0"><table><thead><tr>${['페르소나','수익률','MDD','총 회전율','평균 노출','세션','비교 자격'].map(t=>`<th scope="col">${t}</th>`).join('')}</tr></thead><tbody>${comparison.rows.map(r=>`<tr>${cell(esc(list.find(p=>p.name===r.name)?.label||r.name))}${cell(number(r.return_pct,'%'))}${cell(number(r.mdd,'%'))}${cell(number(r.turnover,'×'))}${cell(number(r.average_exposure==null?null:r.average_exposure*100,'%'))}${cell(esc(r.n_sessions))}${cell(esc(r.eligible?'짝 비교 가능':r.reason))}</tr>`).join('')}</tbody></table></div>`:'<p class="pi-caption">공통 기간 비교 자료가 아직 없습니다.</p>'}<p class="pi-caption">공통 첫 평가액 기준 · 회전율은 기간 총 체결 명목 / 평균 NAV · 누락된 가격과 수수료는 0으로 추정하지 않습니다.</p>${(comparison.groups||[]).map(g=>`<p class="pi-caption">${esc(g.name)} · 공통 결정 ${esc(g.common_decisions||0)}건 중 목표 구성 차이 ${esc(g.different_targets||0)}건${g.treatment_observed?'':' — 전략 변경 효과 미관측'}</p>`).join('')}<p class="pi-caption">장중 체결은 응답 수신 시각 기준 모의체결이며 거래량 1% 제한을 적용하지 않습니다. 스윙과 당일 청산형은 진입·손절 조건도 달라 보유기간만의 효과로 비교할 수 없습니다.</p>`;
    applyFilter(panel);
  }
  async function refresh() {
    if (busy) return;
    busy = true;
    let failed = false;
    const button = document.querySelector('#paper-integrity .pi-refresh');
    if(button){button.disabled=true;button.textContent='확인 중…';}
    try {
      const results=await Promise.allSettled(['/api/dashboard','/api/operations'].map(async url=>{
        const response=await fetch(url,{credentials:'same-origin',signal:AbortSignal.timeout(15000)});
        if(!response.ok) throw new Error('fetch failed');
        return response.json();
      }));
      failed=results[0].status!=='fulfilled';
      if(!failed)data=results[0].value;
      operationsFailed=results[1].status!=='fulfilled';
      if(!operationsFailed)operations=results[1].value;
    } catch (_) {failed=true;operationsFailed=true;}
    finally {
      busy=false;
      render();
      const panel=document.querySelector('#paper-integrity');
      if(panel){
        const b=panel.querySelector('.pi-refresh'); b.disabled=false;b.innerHTML='상태 새로고침 <span aria-hidden="true">↻</span>';
        const notice=panel.querySelector('.pi-connection');notice.hidden=!failed;
        notice.textContent=data?'최신 상태를 가져오지 못했습니다. 아래 내용은 마지막으로 받은 기록입니다.':'상태를 가져오지 못했습니다. 잠시 후 다시 시도해 주세요.';
      }
    }
  }
  new MutationObserver(()=>{const host=document.querySelector('[data-page="paper"], [data-page="persona"]');if(host&&!host.querySelector('#paper-integrity'))render();}).observe(document.body,{childList:true,subtree:true});
  render();refresh();setInterval(refresh,60000);
})();
