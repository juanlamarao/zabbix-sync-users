import React, { useEffect, useMemo, useState } from 'react'
import { createRoot } from 'react-dom/client'
import './styles.css'

type Status = 'missing' | 'different' | 'equal'
type Category = 'roles' | 'usergroups' | 'mediatypes' | 'scripts' | 'users' | 'actions'

type InventoryItem = {
  name: string
  status: Status
  source_id?: string
  target_id?: string | null
  notes: string[]
}

type Inventory = {
  versions: { source: string; target: string }
  categories: Record<Category, InventoryItem[]>
  counts: Record<Category, { total: number; missing: number; different: number; equal: number }>
  limitations: string[]
}

type Conn = { name: string; url: string; username: string; password: string; token: string; verify_ssl: boolean }
type Config = { source: Conn; target: Conn }

type Preview = {
  auto_added: Record<Category, string[]>
  items: Array<{category: Category; name: string; action: string; warnings?: string[]; payload_preview?: unknown}>
  blocked: number
}

type JobLog = {
  seq: number
  timestamp: string
  level: 'debug' | 'info' | 'warning' | 'error' | 'success'
  message: string
}

type JobSnapshot = {
  job_id: string
  kind: 'preview' | 'sync'
  status: 'queued' | 'running' | 'completed' | 'failed'
  logs: JobLog[]
  result: any
  error?: string | null
}

const categories: Array<{key: Category; label: string}> = [
  { key: 'users', label: 'Usuários' },
  { key: 'usergroups', label: 'Grupos de usuários' },
  { key: 'roles', label: 'Roles' },
  { key: 'mediatypes', label: 'Media types' },
  { key: 'actions', label: 'Trigger actions' },
  { key: 'scripts', label: 'Scripts' },
]

async function api<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, { ...init, headers: { 'Content-Type': 'application/json', ...(init?.headers || {}) } })
  const body = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(body.detail || `HTTP ${r.status}`)
  return body
}

function App() {
  const [tab, setTab] = useState<'sync'|'connections'>('sync')
  const [inventory, setInventory] = useState<Inventory | null>(null)
  const [active, setActive] = useState<Category>('users')
  const [selected, setSelected] = useState<Record<Category, Set<string>>>(() => Object.fromEntries(categories.map(c => [c.key, new Set()])) as Record<Category, Set<string>>)
  const [query, setQuery] = useState('')
  const [statusFilter, setStatusFilter] = useState<'all'|Status>('all')
  const [autoDeps, setAutoDeps] = useState(true)
  const [temporaryPassword, setTemporaryPassword] = useState('')
  const [loading, setLoading] = useState(false)
  const [message, setMessage] = useState('')
  const [preview, setPreview] = useState<Preview | null>(null)
  const [syncResult, setSyncResult] = useState<any>(null)
  const [config, setConfig] = useState<Config | null>(null)
  const [testResult, setTestResult] = useState<any>(null)
  const [jobLogs, setJobLogs] = useState<JobLog[]>([])
  const [jobStatus, setJobStatus] = useState<JobSnapshot['status'] | 'idle'>('idle')
  const [jobKind, setJobKind] = useState<'preview' | 'sync' | null>(null)

  const loadInventory = async () => {
    setLoading(true); setMessage(''); setPreview(null)
    try { setInventory(await api<Inventory>('/api/inventory')) }
    catch (e:any) { setMessage(e.message) }
    finally { setLoading(false) }
  }

  useEffect(() => { loadInventory() }, [])
  useEffect(() => { if (tab === 'connections' && !config) api<Config>('/api/config').then(setConfig).catch(e => setMessage(e.message)) }, [tab])

  const rows = useMemo(() => {
    const list = inventory?.categories[active] || []
    return list.filter(i => (statusFilter === 'all' || i.status === statusFilter) && i.name.toLowerCase().includes(query.toLowerCase()))
  }, [inventory, active, query, statusFilter])

  const selectionPayload = () => ({
    selections: Object.fromEntries(categories.map(c => [c.key, Array.from(selected[c.key])])),
    auto_dependencies: autoDeps,
    temporary_password: temporaryPassword,
  })

  const toggle = (category: Category, name: string) => {
    setPreview(null)
    setSelected(prev => {
      const next = { ...prev, [category]: new Set(prev[category]) }
      next[category].has(name) ? next[category].delete(name) : next[category].add(name)
      return next
    })
  }

  const selectVisible = (mode: 'all'|'pending'|'clear') => {
    setPreview(null)
    setSelected(prev => {
      const next = { ...prev, [active]: new Set(prev[active]) }
      if (mode === 'clear') next[active].clear()
      else for (const r of rows) if (mode === 'all' || r.status !== 'equal') next[active].add(r.name)
      return next
    })
  }

  const runJob = async (kind: 'preview' | 'sync') => {
    setJobLogs([])
    setJobKind(kind)
    setJobStatus('queued')
    const started = await api<{job_id:string}>(`/api/jobs/${kind}`, { method: 'POST', body: JSON.stringify(selectionPayload()) })
    while (true) {
      const snapshot = await api<JobSnapshot>(`/api/jobs/${started.job_id}`)
      setJobLogs(snapshot.logs || [])
      setJobStatus(snapshot.status)
      if (snapshot.status === 'completed') return snapshot.result
      if (snapshot.status === 'failed') throw new Error(snapshot.error || `Job ${kind} falhou`)
      await new Promise(resolve => setTimeout(resolve, 500))
    }
  }

  const previewSync = async () => {
    setLoading(true); setMessage(''); setSyncResult(null)
    try { setPreview(await runJob('preview') as Preview) }
    catch (e:any) { setMessage(e.message) }
    finally { setLoading(false) }
  }

  const runSync = async () => {
    if (!preview || preview.blocked > 0) return
    if (!confirm('Aplicar a sincronização selecionada do Zabbix 1 para o Zabbix 2?')) return
    setLoading(true); setMessage('')
    try {
      setSyncResult(await runJob('sync'))
      await loadInventory()
    } catch (e:any) { setMessage(e.message) }
    finally { setLoading(false) }
  }

  const saveConfig = async () => {
    if (!config) return
    setLoading(true); setMessage('')
    try {
      setConfig(await api<Config>('/api/config', { method: 'PUT', body: JSON.stringify(config) }))
      setMessage('Conexões salvas.')
      setInventory(null)
    } catch (e:any) { setMessage(e.message) }
    finally { setLoading(false) }
  }

  const testConnections = async () => {
    setLoading(true); setMessage('')
    try { setTestResult(await api('/api/test-connections', { method: 'POST' })) }
    catch (e:any) { setMessage(e.message) }
    finally { setLoading(false) }
  }

  const totalSelected = categories.reduce((n,c) => n + selected[c.key].size, 0)

  return <div className="app">
    <header>
      <div>
        <h1>Zabbix Sync Manager</h1>
        <p>Equalização seletiva e unidirecional: <strong>Zabbix 1 → Zabbix 2</strong></p>
      </div>
      <nav>
        <button className={tab==='sync'?'active':''} onClick={()=>setTab('sync')}>Sincronização</button>
        <button className={tab==='connections'?'active':''} onClick={()=>setTab('connections')}>Conexões</button>
      </nav>
    </header>

    {message && <div className={message.includes('salvas')?'notice ok':'notice error'}>{message}</div>}

    {tab === 'connections' ? <Connections config={config} setConfig={setConfig} onSave={saveConfig} onTest={testConnections} testResult={testResult} loading={loading} /> : <>
      <section className="topbar">
        <div className="version-card"><span>Zabbix 1</span><b>{inventory?.versions.source || '—'}</b></div>
        <div className="arrow">→</div>
        <div className="version-card"><span>Zabbix 2</span><b>{inventory?.versions.target || '—'}</b></div>
        <button onClick={loadInventory} disabled={loading}>{loading ? 'Carregando…' : 'Atualizar inventário'}</button>
      </section>

      {inventory && <div className="layout">
        <aside>
          {categories.map(c => {
            const cnt = inventory.counts[c.key]
            return <button key={c.key} className={active===c.key?'cat active':'cat'} onClick={()=>{setActive(c.key);setQuery('');setStatusFilter('all')}}>
              <span>{c.label}</span>
              <small>{cnt.missing + cnt.different} pendentes / {cnt.total}</small>
            </button>
          })}
          <div className="legend">
            <div><i className="dot missing"/> Ausente</div>
            <div><i className="dot different"/> Diferente</div>
            <div><i className="dot equal"/> Equalizado</div>
          </div>
        </aside>

        <main>
          <div className="toolbar">
            <input placeholder="Filtrar por nome…" value={query} onChange={e=>setQuery(e.target.value)} />
            <select value={statusFilter} onChange={e=>setStatusFilter(e.target.value as any)}>
              <option value="all">Todos os status</option><option value="missing">Ausentes</option><option value="different">Diferentes</option><option value="equal">Equalizados</option>
            </select>
            <button onClick={()=>selectVisible('pending')}>Selecionar pendentes</button>
            <button onClick={()=>selectVisible('all')}>Selecionar visíveis</button>
            <button className="ghost" onClick={()=>selectVisible('clear')}>Limpar categoria</button>
          </div>

          <div className="table-wrap">
            <table>
              <thead><tr><th></th><th>Nome</th><th>Status</th><th>ID local Z1</th><th>ID local Z2</th><th>Observação</th></tr></thead>
              <tbody>{rows.map(r => <tr key={r.name} className={selected[active].has(r.name)?'selected-row':''}>
                <td><input type="checkbox" checked={selected[active].has(r.name)} onChange={()=>toggle(active,r.name)} /></td>
                <td><b>{r.name}</b></td>
                <td><span className={`badge ${r.status}`}>{r.status==='missing'?'Ausente':r.status==='different'?'Diferente':'Equalizado'}</span></td>
                <td className="mono">{r.source_id}</td><td className="mono">{r.target_id || '—'}</td>
                <td className="note">{r.notes?.[0] || '—'}</td>
              </tr>)}</tbody>
            </table>
            {rows.length===0 && <div className="empty">Nenhum item encontrado.</div>}
          </div>
        </main>
      </div>}

      {inventory && <section className="sync-panel">
        <div className="sync-options">
          <label><input type="checkbox" checked={autoDeps} onChange={e=>{setAutoDeps(e.target.checked);setPreview(null)}} /> Incluir dependências automaticamente</label>
          <label className="password-field">Senha temporária para <b>novos usuários</b><input type="password" value={temporaryPassword} onChange={e=>{setTemporaryPassword(e.target.value);setPreview(null)}} placeholder="Obrigatória somente se houver usuário novo" /></label>
          <div className="selection-count"><b>{totalSelected}</b> selecionados manualmente</div>
        </div>
        <div className="actions"><button className="primary" disabled={loading || totalSelected===0} onClick={previewSync}>Gerar preview</button><button className="danger" disabled={loading || !preview || preview.blocked>0} onClick={runSync}>Sincronizar agora</button></div>
      </section>}

      {inventory && <DebugTerminal logs={jobLogs} status={jobStatus} kind={jobKind} onClear={()=>setJobLogs([])} />}
      {preview && <PreviewPanel preview={preview} />}
      {syncResult && <ResultPanel result={syncResult} />}

      {inventory && <section className="limitations"><h3>Regras e limitações</h3>{inventory.limitations.map((x,i)=><p key={i}>• {x}</p>)}</section>}
    </>}
  </div>
}

function DebugTerminal({logs,status,kind,onClear}:{logs:JobLog[];status:JobSnapshot['status']|'idle';kind:'preview'|'sync'|null;onClear:()=>void}) {
  const statusLabel = status === 'running' ? 'Executando' : status === 'queued' ? 'Na fila' : status === 'completed' ? 'Concluído' : status === 'failed' ? 'Falhou' : 'Aguardando'
  return <section className="debug-panel">
    <div className="debug-header">
      <div><h2>Log da operação</h2><span>Debug do {kind === 'sync' ? 'sync' : kind === 'preview' ? 'preview' : 'preview/sync'} em tempo real</span></div>
      <div className="debug-actions"><span className={`job-status ${status}`}>{statusLabel}</span><button className="ghost" onClick={onClear} disabled={logs.length===0}>Limpar</button></div>
    </div>
    <div className="debug-terminal" aria-live="off">
      {logs.length === 0 ? <div className="debug-empty">Os logs de “Gerar preview” e “Sincronizar agora” aparecerão aqui.</div> : logs.map(log => {
        const time = new Date(log.timestamp).toLocaleTimeString('pt-BR', {hour12:false})
        return <div className={`debug-line ${log.level}`} key={log.seq}><span className="debug-time">{time}</span><span className="debug-level">{log.level.toUpperCase().padEnd(7, ' ')}</span><span>{log.message}</span></div>
      })}
    </div>
  </section>
}

function PreviewPanel({preview}:{preview:Preview}) {
  const auto = Object.entries(preview.auto_added).flatMap(([c,names]) => names.map(n=>`${c}: ${n}`))
  return <section className="panel"><div className="panel-title"><h2>Preview da sincronização</h2><span className={preview.blocked?'badge blocked':'badge equal'}>{preview.blocked} bloqueados</span></div>
    {auto.length>0 && <div className="auto-deps"><b>Dependências adicionadas automaticamente:</b> {auto.join(' • ')}</div>}
    <table><thead><tr><th>Tipo</th><th>Nome</th><th>Ação</th><th>Avisos</th></tr></thead><tbody>
      {preview.items.map((r,i)=><tr key={`${r.category}-${r.name}-${i}`}><td>{r.category}</td><td><b>{r.name}</b></td><td><span className={`badge ${r.action}`}>{r.action}</span></td><td className="note">{r.warnings?.join(' • ') || '—'}</td></tr>)}
    </tbody></table>
  </section>
}

function ResultPanel({result}:{result:any}) {
  return <section className="panel"><div className="panel-title"><h2>Resultado</h2><span>{result.summary.created} criados • {result.summary.updated} atualizados • {result.summary.skipped} ignorados • {result.summary.errors} erros</span></div>
    <table><thead><tr><th>Tipo</th><th>Nome</th><th>Status</th><th>Detalhe</th></tr></thead><tbody>
      {result.results.map((r:any,i:number)=><tr key={i}><td>{r.category}</td><td><b>{r.name}</b></td><td><span className={`badge ${r.status}`}>{r.status}</span></td><td className="note">{r.message || r.warnings?.join(' • ') || '—'}</td></tr>)}
    </tbody></table>
  </section>
}

function Connections({config,setConfig,onSave,onTest,testResult,loading}:{config:Config|null;setConfig:any;onSave:()=>void;onTest:()=>void;testResult:any;loading:boolean}) {
  if (!config) return <div className="loading">Carregando conexões…</div>
  const update = (side:'source'|'target', key:keyof Conn, value:any) => setConfig({...config,[side]:{...config[side],[key]:value}})
  return <section className="connections">
    <div className="connection-info"><h2>Conexões Zabbix</h2><p>Informe a URL de <code>api_jsonrpc.php</code> acessível pelo backend. Se <b>API Token</b> estiver preenchido ele tem prioridade sobre usuário/senha.</p></div>
    <div className="conn-grid">{(['source','target'] as const).map((side,idx)=><div className="conn-card" key={side}>
      <h3>{idx===0?'Zabbix 1 — origem':'Zabbix 2 — destino'}</h3>
      <label>Nome<input value={config[side].name} onChange={e=>update(side,'name',e.target.value)} /></label>
      <label>URL da API<input value={config[side].url} onChange={e=>update(side,'url',e.target.value)} /></label>
      <label>Usuário<input value={config[side].username} onChange={e=>update(side,'username',e.target.value)} /></label>
      <label>Senha<input type="password" value={config[side].password} onChange={e=>update(side,'password',e.target.value)} /></label>
      <label>API Token<input type="password" value={config[side].token} onChange={e=>update(side,'token',e.target.value)} /></label>
      <label className="check"><input type="checkbox" checked={config[side].verify_ssl} onChange={e=>update(side,'verify_ssl',e.target.checked)} /> Validar certificado TLS/SSL</label>
      {testResult?.[side] && <div className={testResult[side].ok?'test ok':'test error'}>{testResult[side].ok?`Conectado — ${testResult[side].version}`:testResult[side].error}</div>}
    </div>)}</div>
    <div className="connection-actions"><button onClick={onTest} disabled={loading}>Testar conexões</button><button className="primary" onClick={onSave} disabled={loading}>Salvar</button></div>
    <div className="warning"><b>Atenção:</b> este portal foi solicitado sem autenticação. Restrinja a porta do Sync Manager à sua rede administrativa/VPN e não o exponha diretamente à Internet.</div>
  </section>
}

createRoot(document.getElementById('root')!).render(<React.StrictMode><App /></React.StrictMode>)
