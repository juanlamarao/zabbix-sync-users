import React, { useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import './styles.css'

type Conn = { name:string; url:string; username:string; password:string; token:string; verify_ssl:boolean }
type Config = { source:Conn; target:Conn }
type Front = {
  id:string; name:string; source_groups:string[]; target_groups:string[]; source_enabled_hosts_only:boolean;
  event_window_hours:number; event_clock_tolerance_seconds:number; max_events_per_side:number;
  data_clock_tolerance_seconds:number; data_stale_after_minutes:number; numeric_value_tolerance:number;
}
type RowStatus = 'equal'|'different'|'missing'|'extra'
type Diff = { field:string; source:any; target:any; delta?:number|null }
type CompareRow = { key:string; name:string; host?:string|null; status:RowStatus; source:any; target:any; differences:Diff[]; notes?:string[]; warning?:boolean; issue_state?:string; stale?:string; clock_delta_seconds?:number }
type Counts = {total:number;equal:number;different:number;missing:number;extra:number;warning:number}
type Comparison = {
  section:string; front:Front; versions:{source:string;target:string}; host_counts:{source:number;target:number};
  counts:Counts; filtered_counts?:Counts; rows:CompareRow[]; warnings:string[]; generated_at:number; trace_id?:string;
  pagination?:{page:number;page_size:number;filtered_total:number;pages:number;from:number;to:number};
  runtime?:{batch_size:number;api_timeout_seconds:number;cache_ttl_seconds:number};
}
type LogEntry = {seq:number;ts:number;level:string;context:string;message:string}

type SectionKey = 'hosts'|'templates'|'items'|'triggers'|'discoveries'|'tags'|'macros'|'data'|'events'|'problems'|'interfaces'|'unsupported'|'lld_health'

const sections: Array<{group:string; key:SectionKey; label:string; hint:string}> = [
  {group:'Configuração', key:'hosts', label:'Hosts', hint:'Nome, status, grupos, templates e interfaces'},
  {group:'Configuração', key:'templates', label:'Templates', hint:'Somente templates dos hosts da frente + cadeia recursiva de templates-pai'},
  {group:'Configuração', key:'items', label:'Itens', hint:'Key, template raiz, tipo, intervalos, preprocessamento e configuração'},
  {group:'Configuração', key:'triggers', label:'Triggers', hint:'Template raiz, expressões, severidade, status, dependências e tags'},
  {group:'Configuração', key:'discoveries', label:'Discoveries', hint:'Regras LLD, filtros/condições, macro paths, overrides e lifecycle'},
  {group:'Configuração', key:'tags', label:'Tags', hint:'Tags de host, item e trigger'},
  {group:'Configuração', key:'macros', label:'Macros', hint:'Macros de host; SECRET_TEXT sem expor valor'},
  {group:'Execução / saúde', key:'data', label:'Dados coletados', hint:'Último valor, último clock e stale'},
  {group:'Execução / saúde', key:'events', label:'Eventos', hint:'Eventos recentes pareados por identidade lógica e tolerância de clock'},
  {group:'Execução / saúde', key:'problems', label:'Problemas atuais', hint:'Problemas abertos por trigger lógica'},
  {group:'Execução / saúde', key:'interfaces', label:'Interfaces', hint:'Configuração, available e erro de interface'},
  {group:'Execução / saúde', key:'unsupported', label:'Não suportados', hint:'Itens, triggers e LLD em erro/not supported'},
  {group:'Execução / saúde', key:'lld_health', label:'Saúde LLD', hint:'Estado das regras e recursos perdidos'},
]

async function api<T>(url:string, init?:RequestInit):Promise<T>{
  const r = await fetch(url,{...init,headers:{'Content-Type':'application/json',...(init?.headers||{})}})
  const body = await r.json().catch(()=>({}))
  if(!r.ok){const d=body.detail;throw new Error(typeof d==='string'?d:JSON.stringify(d||`HTTP ${r.status}`))}
  return body
}

function emptyFront():Front{return {id:'',name:'',source_groups:[],target_groups:[],source_enabled_hosts_only:true,event_window_hours:24,event_clock_tolerance_seconds:10,max_events_per_side:5000,data_clock_tolerance_seconds:120,data_stale_after_minutes:30,numeric_value_tolerance:0}}
function statusLabel(s:RowStatus){return s==='equal'?'Equal':s==='different'?'Diferente':s==='missing'?'Ausente no Z2':'Extra no Z2'}
function formatValue(v:any){if(v===null||v===undefined||v==='')return '—';if(typeof v==='object')return JSON.stringify(v);return String(v)}
function formatClock(v:any){const n=Number(v||0);return n?new Date(n*1000).toLocaleString('pt-BR'):'—'}
function pretty(v:any){return JSON.stringify(v,null,2)??String(v)}
function csvCell(v:any){const s=String(v??'').replace(/"/g,'""');return `"${s}"`}
function download(name:string,content:string,type:string){const b=new Blob([content],{type});const u=URL.createObjectURL(b);const a=document.createElement('a');a.href=u;a.download=name;a.click();URL.revokeObjectURL(u)}

function App(){
  const [tab,setTab]=useState<'compare'|'fronts'|'connections'>('compare')
  const [fronts,setFronts]=useState<Front[]>([]); const [frontId,setFrontId]=useState(''); const [section,setSection]=useState<SectionKey>('hosts')
  const [comparison,setComparison]=useState<Comparison|null>(null); const [loading,setLoading]=useState(false); const [message,setMessage]=useState('')
  const [query,setQuery]=useState(''); const [statusFilter,setStatusFilter]=useState<'all'|RowStatus>('all'); const [onlyWarnings,setOnlyWarnings]=useState(false)
  const [page,setPage]=useState(1); const [pageSize,setPageSize]=useState(200)
  const [config,setConfig]=useState<Config|null>(null); const [testResult,setTestResult]=useState<any>(null); const [groups,setGroups]=useState<any>(null); const [editing,setEditing]=useState<Front|null>(null)
  const [logs,setLogs]=useState<LogEntry[]>([]); const [consoleOpen,setConsoleOpen]=useState(true); const logSeq=useRef(0); const scopeRef=useRef(''); const [jobInfo,setJobInfo]=useState<any>(null)

  const loadFronts=async()=>{const d=await api<{fronts:Front[]}>('/api/fronts');setFronts(d.fronts);if(!frontId&&d.fronts.length)setFrontId(d.fronts[0].id)}
  useEffect(()=>{loadFronts().catch(e=>setMessage(e.message))},[])
  useEffect(()=>{if(tab==='connections'&&!config)api<Config>('/api/config').then(setConfig).catch(e=>setMessage(e.message))},[tab])
  useEffect(()=>{if(tab==='fronts')loadGroups()},[tab])

  const pollLogs=async()=>{try{const d=await api<{entries:LogEntry[];latest_seq:number}>(`/api/logs?after=${logSeq.current}&limit=500`);if(d.entries.length){logSeq.current=d.latest_seq;setLogs(old=>[...old,...d.entries].slice(-1200))}}catch{/* console must never break the app */}}
  useEffect(()=>{pollLogs();const t=window.setInterval(pollLogs,1200);return()=>window.clearInterval(t)},[])
  useEffect(()=>{if(loading||message)setConsoleOpen(true)},[loading,message])

  const loadGroups=async()=>{try{setGroups(await api('/api/groups'))}catch(e:any){setMessage(e.message)}}
  const loadPage=async()=>{if(!frontId)return;setLoading(true);setMessage('');try{
    const p=new URLSearchParams({page:String(page),page_size:String(pageSize),query,status:statusFilter,only_warnings:String(onlyWarnings)})
    setComparison(await api<Comparison>(`/api/compare/${encodeURIComponent(frontId)}/${section}?${p}`))
  }catch(e:any){if(!String(e.message).includes('ainda não coletada'))setComparison(null);setMessage(e.message)}finally{setLoading(false)}}

  const collectAndLoad=async(refresh:boolean,requestedPage?:number)=>{if(!frontId)return;setLoading(true);setMessage('');setConsoleOpen(true);try{
    let job:any=await api(`/api/collect/${encodeURIComponent(frontId)}/${section}?refresh=${refresh?'true':'false'}`,{method:'POST'})
    setJobInfo(job)
    while(job.status==='queued'||job.status==='running'){
      await new Promise(resolve=>window.setTimeout(resolve,900))
      job=await api(`/api/collect/jobs/${encodeURIComponent(job.id)}`)
      setJobInfo(job)
    }
    if(job.status==='failed')throw new Error(job.error||'Falha na coleta')
    const p=new URLSearchParams({page:String(requestedPage??page),page_size:String(pageSize),query,status:statusFilter,only_warnings:String(onlyWarnings)})
    setComparison(await api<Comparison>(`/api/compare/${encodeURIComponent(frontId)}/${section}?${p}`))
  }catch(e:any){setComparison(null);setMessage(e.message)}finally{setLoading(false)}}

  useEffect(()=>{if(tab!=='compare'||!frontId)return;const scope=`${frontId}:${section}`;if(scopeRef.current!==scope){scopeRef.current=scope;setComparison(null);collectAndLoad(false);return}if(!comparison)return;const t=window.setTimeout(()=>loadPage(),query?400:30);return()=>window.clearTimeout(t)},[tab,frontId,section,page,pageSize,query,statusFilter,onlyWarnings])
  const changeSection=(s:SectionKey)=>{setSection(s);setQuery('');setStatusFilter('all');setOnlyWarnings(false);setPage(1);setComparison(null);setJobInfo(null)}
  const refresh=()=>{setPage(1);collectAndLoad(true,1)}

  const saveConfig=async()=>{if(!config)return;setLoading(true);try{setConfig(await api('/api/config',{method:'PUT',body:JSON.stringify(config)}));setMessage('Conexões salvas.');setTestResult(null);await loadGroups()}catch(e:any){setMessage(e.message)}finally{setLoading(false)}}
  const testConnections=async()=>{setLoading(true);try{setTestResult(await api('/api/test-connections',{method:'POST'}))}catch(e:any){setMessage(e.message)}finally{setLoading(false)}}
  const saveFront=async(front:Front)=>{setLoading(true);try{const method=front.id?'PUT':'POST';const url=front.id?`/api/fronts/${encodeURIComponent(front.id)}`:'/api/fronts';await api(url,{method,body:JSON.stringify(front)});setEditing(null);await loadFronts();setMessage('Frente salva.')}catch(e:any){setMessage(e.message)}finally{setLoading(false)}}
  const deleteFront=async(id:string)=>{if(!confirm('Excluir esta frente de comparação?'))return;await api(`/api/fronts/${encodeURIComponent(id)}`,{method:'DELETE'});if(frontId===id)setFrontId('');await loadFronts()}
  const clearConsole=async()=>{await api('/api/logs',{method:'DELETE'});logSeq.current=0;setLogs([]);pollLogs()}

  const exportJson=()=>{if(!comparison)return;download(`zabbix-compare-${comparison.front.name}-${section}-page-${comparison.pagination?.page||1}.json`,JSON.stringify(comparison,null,2),'application/json')}
  const exportCsv=()=>{if(!comparison)return;const lines=[['status','host','name','key','root_template_z1','root_template_z2','differences','notes'].join(';'),...comparison.rows.map(r=>[r.status,r.host||'',r.name,r.key,r.source?.root_template||'',r.target?.root_template||'',JSON.stringify(r.differences||[]),JSON.stringify(r.notes||[])].map(csvCell).join(';'))];download(`zabbix-compare-${comparison.front.name}-${section}-page-${comparison.pagination?.page||1}.csv`,lines.join('\n'),'text/csv;charset=utf-8')}

  return <div className={`app ${consoleOpen?'console-open':''}`}>
    <header className="top-header"><div><h1>Zabbix Environment Compare</h1><p>Comparação read-only por frentes e grupos — otimizada para ambientes grandes com coleta em lotes e cache por seção.</p></div><nav><button className={tab==='compare'?'active':''} onClick={()=>setTab('compare')}>Comparação</button><button className={tab==='fronts'?'active':''} onClick={()=>setTab('fronts')}>Frentes</button><button className={tab==='connections'?'active':''} onClick={()=>setTab('connections')}>Conexões</button></nav></header>
    {message&&<div className={`notice ${message.includes('salv')?'ok':'error'}`}>{message}<button onClick={()=>setMessage('')}>×</button></div>}
    {tab==='connections'&&<Connections config={config} setConfig={setConfig} onSave={saveConfig} onTest={testConnections} testResult={testResult} loading={loading}/>} 
    {tab==='fronts'&&<Fronts fronts={fronts} groups={groups} editing={editing} setEditing={setEditing} onSave={saveFront} onDelete={deleteFront} onReloadGroups={loadGroups}/>} 
    {tab==='compare'&&<CompareView fronts={fronts} frontId={frontId} setFrontId={(v:string)=>{setFrontId(v);setPage(1);setComparison(null)}} section={section} setSection={changeSection} comparison={comparison} loading={loading} jobInfo={jobInfo} onRefresh={refresh} query={query} setQuery={(v:string)=>{setQuery(v);setPage(1)}} statusFilter={statusFilter} setStatusFilter={(v:any)=>{setStatusFilter(v);setPage(1)}} onlyWarnings={onlyWarnings} setOnlyWarnings={(v:boolean)=>{setOnlyWarnings(v);setPage(1)}} page={page} setPage={setPage} pageSize={pageSize} setPageSize={(v:number)=>{setPageSize(v);setPage(1)}} onExportCsv={exportCsv} onExportJson={exportJson}/>} 
    <ConsolePanel logs={logs} open={consoleOpen} setOpen={setConsoleOpen} onClear={clearConsole} loading={loading}/>
  </div>
}

function CompareView(props:any){
  const {fronts,frontId,setFrontId,section,setSection,comparison,loading,jobInfo,onRefresh,query,setQuery,statusFilter,setStatusFilter,onlyWarnings,setOnlyWarnings,page,setPage,pageSize,setPageSize,onExportCsv,onExportJson}=props
  const grouped=Array.from(new Set(sections.map(s=>s.group)));const current=sections.find(s=>s.key===section)!;const showRootTemplate=section==='items'||section==='triggers';const pag=comparison?.pagination
  return <div className="compare-shell"><div className="compare-topbar"><label>Frente<select value={frontId} onChange={e=>setFrontId(e.target.value)}>{fronts.map((f:Front)=><option key={f.id} value={f.id}>{f.name}</option>)}</select></label>{comparison&&<><div className="version-pill"><span>Zabbix 1</span><b>{comparison.versions.source}</b><small>{comparison.host_counts.source} hosts</small></div><div className="vs">×</div><div className="version-pill"><span>Zabbix 2</span><b>{comparison.versions.target}</b><small>{comparison.host_counts.target} hosts</small></div>{comparison.runtime&&<div className="runtime-pill"><small>batch</small><b>{comparison.runtime.batch_size}</b><small>timeout {comparison.runtime.api_timeout_seconds}s</small></div>}</>}{jobInfo&&loading&&<div className="job-pill"><small>job</small><b>{jobInfo.id||'cache'}</b><span>{jobInfo.status}</span></div>}<button onClick={onRefresh} disabled={loading}>{loading?'Coletando…':'Atualizar agora'}</button></div>
    <div className="compare-grid"><aside className="section-nav">{grouped.map(group=><div key={group}><div className="group-title">{group}</div>{sections.filter(s=>s.group===group).map(s=><button key={s.key} className={section===s.key?'active':''} onClick={()=>setSection(s.key)}><span>{s.label}</span><small>{s.hint}</small></button>)}</div>)}</aside>
      <main className="content"><div className="section-heading"><div><h2>{current.label}</h2><p>{current.hint}</p></div>{comparison&&<div className="generated">Atualizado {new Date(comparison.generated_at*1000).toLocaleTimeString('pt-BR')} {comparison.trace_id&&<>· trace <code>{comparison.trace_id}</code></>}</div>}</div>
        {comparison&&<div className="cards"><CountCard label="Total" value={comparison.counts.total}/><CountCard label="Equal" value={comparison.counts.equal} cls="equal"/><CountCard label="Diferente" value={comparison.counts.different} cls="different"/><CountCard label="Ausente Z2" value={comparison.counts.missing} cls="missing"/><CountCard label="Extra Z2" value={comparison.counts.extra} cls="extra"/><CountCard label="Alertas" value={comparison.counts.warning} cls="warning"/></div>}
        {comparison?.warnings?.length>0&&<div className="warning-box">{comparison.warnings.map((w:string,i:number)=><div key={i}>⚠ {w}</div>)}</div>}
        <div className="toolbar"><input placeholder="Filtrar host, nome, key, template raiz ou diferença…" value={query} onChange={e=>setQuery(e.target.value)}/><select value={statusFilter} onChange={e=>setStatusFilter(e.target.value)}><option value="all">Todos os status</option><option value="different">Diferentes</option><option value="missing">Ausentes no Z2</option><option value="extra">Extras no Z2</option><option value="equal">Equal</option></select><label className="check"><input type="checkbox" checked={onlyWarnings} onChange={e=>setOnlyWarnings(e.target.checked)}/> somente alertas</label><select value={pageSize} onChange={e=>setPageSize(Number(e.target.value))}><option value={100}>100/página</option><option value={200}>200/página</option><option value={500}>500/página</option><option value={1000}>1000/página</option></select><button onClick={onExportCsv} disabled={!comparison}>CSV página</button><button onClick={onExportJson} disabled={!comparison}>JSON página</button></div>
        {pag&&<div className="pagination"><span>Mostrando {pag.from}-{pag.to} de {pag.filtered_total} após filtros</span><div><button disabled={loading||page<=1} onClick={()=>setPage(1)}>«</button><button disabled={loading||page<=1} onClick={()=>setPage(page-1)}>‹</button><b>Página {pag.page} / {pag.pages}</b><button disabled={loading||page>=pag.pages} onClick={()=>setPage(page+1)}>›</button><button disabled={loading||page>=pag.pages} onClick={()=>setPage(pag.pages)}>»</button></div></div>}
        <div className="table-wrap">{loading&&!comparison?<div className="loading">Coletando em lotes. Acompanhe a console abaixo…</div>:<table><thead><tr><th>Status</th><th>Host</th><th>Objeto</th>{showRootTemplate&&<th>Template raiz</th>}<th>Diferenças</th><th>Alertas</th><th></th></tr></thead><tbody>{(comparison?.rows||[]).map((r:CompareRow)=><ComparisonRow key={r.key} row={r} section={section} showRootTemplate={showRootTemplate}/>)}</tbody></table>}{!loading&&comparison&&comparison.rows.length===0&&<div className="empty">Nenhuma linha para o filtro atual.</div>}</div>
      </main></div></div>
}

function ComparisonRow({row,section,showRootTemplate}:{row:CompareRow;section:SectionKey;showRootTemplate:boolean}){const [open,setOpen]=useState(false);const cols=showRootTemplate?7:6;return <><tr className={row.warning?'has-warning':''}><td><span className={`badge ${row.status}`}>{statusLabel(row.status)}</span></td><td className="mono">{row.host||'—'}</td><td><b>{row.name}</b><small className="keyline">{row.key}</small>{section==='data'&&<small className="runtime-line">Z1: {formatValue(row.source?.lastvalue)} @ {formatClock(row.source?.lastclock)}<br/>Z2: {formatValue(row.target?.lastvalue)} @ {formatClock(row.target?.lastclock)}</small>}{section==='discoveries'&&<LldSummary row={row}/>}</td>{showRootTemplate&&<td><RootTemplate row={row}/></td>}<td>{row.differences?.length?<div className="diff-tags">{row.differences.slice(0,4).map((d,i)=><span key={i}>{d.field}</span>)}{row.differences.length>4&&<span>+{row.differences.length-4}</span>}</div>:row.status==='equal'?'—':<span className="muted">presença</span>}</td><td>{row.warning?<span className="warn-text">⚠ {row.notes?.[0]||row.issue_state||row.stale||'Atenção'}</span>:'—'}</td><td><button className="ghost" onClick={()=>setOpen(!open)}>{open?'Fechar':'Detalhes'}</button></td></tr>{open&&<tr className="detail-row"><td colSpan={cols}><RowDetail row={row}/></td></tr>}</>}
function rootLabel(obj:any){if(!obj)return '—';return obj.root_template||'Direto no host'}
function RootTemplate({row}:{row:CompareRow}){const s=rootLabel(row.source),d=rootLabel(row.target);if(s===d)return <span className="root-template">{s}</span>;return <span className="root-template"><small>Z1</small>{s}<br/><small>Z2</small>{d}</span>}
function LldSummary({row}:{row:CompareRow}){const text=(obj:any)=>obj?`filtro ${(obj.filter?.conditions||[]).length} · paths ${(obj.lld_macro_paths||[]).length} · overrides ${(obj.overrides||[]).length}`:'—';return <small className="runtime-line">LLD Z1: {text(row.source)}<br/>LLD Z2: {text(row.target)}</small>}
function RowDetail({row}:{row:CompareRow}){return <div className="detail-grid"><div><h4>Diferenças</h4>{row.differences?.length?<table className="mini"><thead><tr><th>Campo</th><th>Zabbix 1</th><th>Zabbix 2</th></tr></thead><tbody>{row.differences.map((d,i)=><tr key={i}><td>{d.field}</td><td><pre>{pretty(d.source)}</pre></td><td><pre>{pretty(d.target)}</pre></td></tr>)}</tbody></table>:<p className="muted">Sem diferença de conteúdo normalizado.</p>}</div><div className="payloads"><details><summary>Objeto normalizado — Zabbix 1</summary><pre>{pretty(row.source)}</pre></details><details><summary>Objeto normalizado — Zabbix 2</summary><pre>{pretty(row.target)}</pre></details>{row.notes?.map((n,i)=><p key={i} className="detail-note">{n}</p>)}</div></div>}
function CountCard({label,value,cls}:{label:string;value:number;cls?:string}){return <div className={`count-card ${cls||''}`}><span>{label}</span><b>{value}</b></div>}

function ConsolePanel({logs,open,setOpen,onClear,loading}:{logs:LogEntry[];open:boolean;setOpen:(v:boolean)=>void;onClear:()=>void;loading:boolean}){const end=useRef<HTMLDivElement|null>(null);useEffect(()=>{if(open)end.current?.scrollIntoView({block:'end'})},[logs,open]);return <div className={`console-panel ${open?'open':'closed'}`}><div className="console-head"><div><b>Console</b>{loading&&<span className="console-running">● coleta em andamento</span>}<small>{logs.length?`último #${logs[logs.length-1].seq}`:'sem logs'}</small></div><div><button onClick={onClear}>Limpar</button><button onClick={()=>setOpen(!open)}>{open?'Recolher':'Abrir'}</button></div></div>{open&&<div className="console-body">{logs.map(x=><div key={x.seq} className={`console-line ${x.level.toLowerCase()}`}><span>{new Date(x.ts*1000).toLocaleTimeString('pt-BR')}</span><em>{x.level}</em><code>{x.context||'—'}</code><p>{x.message}</p></div>)}<div ref={end}/></div>}</div>}

function Fronts({fronts,groups,editing,setEditing,onSave,onDelete,onReloadGroups}:any){return <div className="page"><div className="page-title"><div><h2>Frentes de comparação</h2><p>Associe grupos do Zabbix 1 e do Zabbix 2 a uma frente operacional. A comparação usa o nome técnico do host e chaves lógicas, nunca IDs.</p></div><button className="primary" onClick={()=>setEditing(emptyFront())}>Nova frente</button></div><div className="front-list">{fronts.map((f:Front)=><div className="front-card" key={f.id}><div><h3>{f.name}</h3><p><b>Z1:</b> {f.source_groups.join(', ')||'—'}</p><p><b>Z2:</b> {f.target_groups.join(', ')||'—'}</p><small>Eventos: {f.event_window_hours}h / tolerância {f.event_clock_tolerance_seconds}s · Dados: clock ±{f.data_clock_tolerance_seconds}s</small></div><div><button onClick={()=>setEditing({...f})}>Editar</button><button className="danger-outline" onClick={()=>onDelete(f.id)}>Excluir</button></div></div>)}</div>{editing&&<FrontEditor front={editing} groups={groups} onChange={setEditing} onSave={()=>onSave(editing)} onCancel={()=>setEditing(null)} onReloadGroups={onReloadGroups}/>}</div>}
function FrontEditor({front,groups,onChange,onSave,onCancel,onReloadGroups}:any){const srcGroups=groups?.source?.groups||[];const dstGroups=groups?.target?.groups||[];const set=(k:string,v:any)=>onChange({...front,[k]:v});return <div className="modal-backdrop"><div className="modal"><div className="modal-head"><h3>{front.id?'Editar frente':'Nova frente'}</h3><button onClick={onCancel}>×</button></div><div className="form-grid"><label className="full">Nome<input value={front.name} onChange={e=>set('name',e.target.value)} placeholder="Ex.: Network, PAN/Network, Linux"/></label><GroupPicker label="Grupos Zabbix 1" groups={srcGroups} selected={front.source_groups} onChange={(v:string[])=>set('source_groups',v)}/><GroupPicker label="Grupos Zabbix 2" groups={dstGroups} selected={front.target_groups} onChange={(v:string[])=>set('target_groups',v)}/><div className="full inline-actions"><button onClick={()=>set('target_groups',[...front.source_groups])}>Copiar grupos Z1 → Z2</button><button onClick={onReloadGroups}>Recarregar grupos</button></div><label className="check full"><input type="checkbox" checked={front.source_enabled_hosts_only} onChange={e=>set('source_enabled_hosts_only',e.target.checked)}/> No Zabbix 1, considerar somente hosts ativos</label><label>Janela de eventos (horas)<input type="number" value={front.event_window_hours} onChange={e=>set('event_window_hours',Number(e.target.value))}/></label><label>Tolerância de clock dos eventos (s)<input type="number" value={front.event_clock_tolerance_seconds} onChange={e=>set('event_clock_tolerance_seconds',Number(e.target.value))}/></label><label>Máximo de eventos por lado<input type="number" value={front.max_events_per_side} onChange={e=>set('max_events_per_side',Number(e.target.value))}/></label><label>Tolerância clock dos dados (s)<input type="number" value={front.data_clock_tolerance_seconds} onChange={e=>set('data_clock_tolerance_seconds',Number(e.target.value))}/></label><label>Considerar dado stale após (min)<input type="number" value={front.data_stale_after_minutes} onChange={e=>set('data_stale_after_minutes',Number(e.target.value))}/></label><label>Tolerância numérica de valor<input type="number" step="any" value={front.numeric_value_tolerance} onChange={e=>set('numeric_value_tolerance',Number(e.target.value))}/></label></div><div className="modal-actions"><button onClick={onCancel}>Cancelar</button><button className="primary" onClick={onSave} disabled={!front.name||!front.source_groups.length||!front.target_groups.length}>Salvar frente</button></div></div></div>}
function GroupPicker({label,groups,selected,onChange}:{label:string;groups:string[];selected:string[];onChange:(v:string[])=>void}){const [q,setQ]=useState('');const list=groups.filter(g=>g.toLowerCase().includes(q.toLowerCase()));const toggle=(g:string)=>onChange(selected.includes(g)?selected.filter(x=>x!==g):[...selected,g]);return <div className="group-picker"><b>{label}</b><input placeholder="Filtrar grupos…" value={q} onChange={e=>setQ(e.target.value)}/><div className="group-options">{list.map(g=><label key={g}><input type="checkbox" checked={selected.includes(g)} onChange={()=>toggle(g)}/><span>{g}</span></label>)}{!list.length&&<small>Nenhum grupo carregado.</small>}</div><small>{selected.length} selecionado(s)</small></div>}
function Connections({config,setConfig,onSave,onTest,testResult,loading}:any){if(!config)return <div className="loading">Carregando conexões…</div>;const update=(side:'source'|'target',key:string,value:any)=>setConfig({...config,[side]:{...config[side],[key]:value}});return <div className="page"><div className="page-title"><div><h2>Conexões</h2><p>Mesma estrutura do Sync Manager: API token ou usuário/senha, com SSL configurável. A ferramenta de comparação não executa escrita.</p></div></div><div className="conn-grid">{(['source','target'] as const).map(side=><div className="conn-card" key={side}><h3>{side==='source'?'Zabbix 1':'Zabbix 2'}</h3><label>Nome<input value={config[side].name} onChange={e=>update(side,'name',e.target.value)}/></label><label>URL da API<input value={config[side].url} onChange={e=>update(side,'url',e.target.value)} placeholder="https://zabbix/api_jsonrpc.php"/></label><label>API token<input type="password" value={config[side].token} onChange={e=>update(side,'token',e.target.value)}/></label><div className="two"><label>Usuário<input value={config[side].username} onChange={e=>update(side,'username',e.target.value)}/></label><label>Senha<input type="password" value={config[side].password} onChange={e=>update(side,'password',e.target.value)}/></label></div><label className="check"><input type="checkbox" checked={config[side].verify_ssl} onChange={e=>update(side,'verify_ssl',e.target.checked)}/> validar certificado SSL</label>{testResult?.[side]&&<div className={`test ${testResult[side].ok?'ok':'error'}`}>{testResult[side].ok?`Conectado · Zabbix ${testResult[side].version}`:testResult[side].error}</div>}</div>)}</div><div className="actions-right"><button onClick={onTest} disabled={loading}>Testar conexões</button><button className="primary" onClick={onSave} disabled={loading}>Salvar</button></div><div className="security-note">O arquivo <code>data/settings.json</code> guarda as credenciais e as frentes. Não publique a porta do portal na Internet e não versione esse arquivo.</div></div>}

createRoot(document.getElementById('root')!).render(<React.StrictMode><App/></React.StrictMode>)
