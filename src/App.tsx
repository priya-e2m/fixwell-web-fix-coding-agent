import { useEffect, useRef, useState } from 'react'
import {
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  Activity,
  Check,
  CheckCircle2,
  Circle,
  Code2,
  Clock3,
  Coins,
  GitBranch,
  GitPullRequest,
  LockKeyhole,
  LayoutGrid,
  House,
  ListTodo,
  MessageSquareMore,
  PanelsTopLeft,
  Menu,
  MessageCircle,
  Paperclip,
  Plus,
  Search,
  Send,
  ShieldCheck,
  Sparkles,
  Terminal,
  X,
  Github,
  LogOut,
  RefreshCw,
  ExternalLink,
} from 'lucide-react'

type Status = 'Queued' | 'Running' | 'Needs input' | 'PR opened' | 'Failed'
type Page = 'auth' | 'landing' | 'board' | 'detail' | 'new' | 'settings' | 'profile'
type WorkspaceSection = 'overview' | 'all' | 'waiting' | 'review'

type StepLog = {
  label: string
  detail: string
  duration: string
  status: 'done' | 'failed' | 'running'
}

type ConversationMessage = { role: 'agent' | 'user'; content: string; createdAt?: string | null }

type Ticket = {
  id: string
  title: string
  repo: string
  repoId?: number
  repoUrl?: string | null
  status: Status
  time: string
  group: 'Today' | 'Earlier'
  description: string
  branch: string
  files: string[]
  tests: string
  buildStatus: 'Passed' | 'Failed' | 'Not run'
  tokens: string
  cost: string
  asker?: string
  prUrl?: string
  runId?: number | null
  error?: string | null
  messages?: ConversationMessage[]
  steps: StepLog[]
}

type Repository = {
  id: number
  name: string
  githubUrl: string | null
  defaultBranch: string
  buildCommand: string
  testCommand: string
  isAvailable?: boolean
}

type Account = { id: number; name: string; email: string; githubConnected: boolean; githubAccount?: string | null }
type ServiceStatus = { provider: string; model: string; modelConfigured: boolean; githubConfigured: boolean; sandboxProvider: string }
type AgentRules = { maxFixAttempts: number }
type UsageTotals = { costUsd: number | null; tokens: number | null }
type UsageData = { hasData: boolean; today: UsageTotals; successRatePercent: number | null; successfulRuns: number; finishedRuns: number; averageDurationSeconds: number | null; averageFixToPrSeconds: number | null; topFailureReasons: { reason: string; count: number }[]; modelUsed: string | null; fallbackTakeovers: number | null; pullRequests: { number: number; title: string; url: string; createdAt: string | null; ticketCode: string; ticketTitle: string; repository: string }[] }
type AuthSession = { authenticated: boolean; sessionExpired: boolean; user?: Account }
type GithubSetupGuide = { hasInstallation: boolean; installationAccount: string | null; repositories: Repository[]; repositoryCount: number; hasRepository: boolean; commandsReady: boolean; firstTicketCreated: boolean; firstTicketCount: number; skipped: boolean; organizationPending: boolean; githubAppAvailable: boolean; installUrl: string | null; manageUrl: string | null }
type SetupNotice = { message: string; action: 'connect' | 'manage' | 'refresh' }

class ApiError extends Error {
  constructor(message: string, readonly status: number, readonly retryAfterSeconds?: number) {
    super(message)
    this.name = 'ApiError'
  }
}

async function apiCall<T>(path: string, init?: RequestInit): Promise<T> {
  const base = import.meta.env.VITE_API_BASE_URL || '/api'
  const response = await fetch(`${base}${path}`, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
  })
  const payload = await response.json().catch(() => ({}))
  if (!response.ok) {
    const retryAfter = Number(response.headers.get('Retry-After'))
    const waitMessage = response.status === 429 && Number.isFinite(retryAfter) && retryAfter > 0
      ? ` Try again in ${retryAfter} seconds.`
      : ''
    const sessionMessage = response.status === 401 && !path.startsWith('/auth/login') && !path.startsWith('/auth/signup')
      ? 'Your session expired. Please sign in again.'
      : (payload.detail || `Request failed (${response.status})`)
    throw new ApiError(`${sessionMessage}${waitMessage}`, response.status, waitMessage ? retryAfter : undefined)
  }
  return payload as T
}

const EMPTY_TICKET: Ticket = { id: '', title: '', repo: '', status: 'Queued', time: '', group: 'Today', description: '', branch: '', files: [], tests: 'Not run', buildStatus: 'Not run', tokens: '0', cost: '$0.0000', messages: [], steps: [] }
const STATUS_BADGE: Record<Status, string> = {
  Queued: 'bg-stone-100 text-stone-700',
  Running: 'bg-[#eef0f1] text-[#42494d]',
  'Needs input': 'bg-[#eef0f1] text-[#42494d]',
  'PR opened': 'bg-emerald-50 text-emerald-700',
  Failed: 'bg-rose-50 text-rose-700',
}

function safeTechnicalDetails(value: string) {
  return value
    .replace(/\b(api[_ -]?key|authorization|bearer|token|private[_ -]?key)\b\s*[:=]\s*[^\s,;]+/gi, '$1=[REDACTED]')
    .replace(/-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----/g, '[REDACTED PRIVATE KEY]')
    .replace(/\b(?:sk-[A-Za-z0-9_-]{12,}|AIza[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9_]{20,}|eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})\b/g, '[REDACTED]')
}

function explainFailure(ticket: Ticket) {
  const failedStep = [...ticket.steps].reverse().find((step) => step.status === 'failed')
  const technical = safeTechnicalDetails([ticket.error, failedStep?.detail].filter(Boolean).join('\n\n') || 'No error details were recorded.')
  const text = technical.toLowerCase()
  if (text.includes('no_tool_call') || text.includes('stopped without completing') || text.includes('returned a message without finishing')) {
    return {
      happened: 'The AI model stopped without completing the task. Retry, or make the ticket more specific, for example by naming the file and the exact change.',
      reason: 'The model returned text instead of calling an available agent tool, even after the agent asked it to continue with a tool.',
      next: 'Retry, or make the ticket more specific, for example by naming the file and the exact change.',
    }
  }
  if (text.includes('429') || text.includes('rate limit') || text.includes('quota')) {
    return { happened: 'A model provider rate limit stopped this run.', reason: technical, next: 'Wait for the provider limit to reset, or configure a provider with available quota, then retry.' }
  }
  if (text.includes('401') || text.includes('invalid api key') || text.includes('authentication failed') || text.includes('unauthorized')) {
    return { happened: 'The model provider rejected its credentials.', reason: technical, next: 'Check the API key and provider access in the backend environment, then retry.' }
  }
  if (text.includes('model unavailable') || text.includes('model not found') || text.includes('unknown model') || (text.includes('http 404') && (text.includes('model') || text.includes('provider')))) {
    return { happened: 'The configured AI model is unavailable.', reason: technical, next: 'Check the model ID and provider configuration, then retry.' }
  }
  if (ticket.buildStatus === 'Failed' || /\brun_build\b/.test(text) || (failedStep?.label === 'run_build')) {
    return { happened: 'The repository build did not pass, so no pull request was opened.', reason: technical, next: 'Check the build output and repository build command, fix the reported issue, then retry.' }
  }
  if (ticket.tests.toLowerCase() === 'failed' || /\brun_tests\b/.test(text) || failedStep?.label === 'run_tests') {
    return { happened: 'The repository tests did not pass, so no pull request was opened.', reason: technical, next: 'Check the test output and repository test command, fix the reported issue, then retry.' }
  }
  if (text.includes('cost limit') || text.includes('maximum cost') || text.includes('cost cap')) {
    return { happened: 'The run reached its configured cost limit and stopped.', reason: technical, next: 'Review the run cost and configured limit before retrying.' }
  }
  if (text.includes('tool-call limit') || text.includes('step limit') || text.includes('maximum steps') || text.includes('tool call limit')) {
    return { happened: 'The agent reached its step limit before it could finish.', reason: technical, next: 'Retry with a smaller, more specific change so the agent can complete it within the step limit.' }
  }
  if ((text.includes('github') || text.includes('installation')) && (text.includes('403') || text.includes('access') || text.includes('permission') || text.includes('denied') || text.includes('not allowed'))) {
    return { happened: 'GitHub denied access to this repository or pull request.', reason: technical, next: 'Check that the repository is selected in the GitHub App installation and that the app can write code and pull requests, then refresh access and retry.' }
  }
  if (text.includes('400') || text.includes('invalid_request') || text.includes('rejected the request')) {
    return { happened: 'The model provider rejected the request.', reason: technical, next: 'Check the configured model and its tool-calling support, then retry.' }
  }
  return { happened: 'The run stopped before it could complete.', reason: 'The cause is unknown from the available run details.', next: 'Review the technical details and retry. If it happens again, make the ticket more specific.' }
}

function BrandLogo({ onClick }: { onClick?: () => void }) {
  return (
    <button type="button" onClick={onClick} className="nv-brand cursor-pointer">
      <span className="nv-brand-mark">
        <Code2 size={16} />
      </span>
      <span>fixwell</span>
      <span className="text-[#171a1c]">.</span>
    </button>
  )
}

function UsagePerformance({ usage, error }: { usage: UsageData | null; error: string }) {
  const money = (value: number | null) => value === null ? 'Not available' : new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', minimumFractionDigits: 4, maximumFractionDigits: 6 }).format(value)
  const count = (value: number | null) => value === null ? 'Not available' : value.toLocaleString()
  const duration = (value: number | null) => value === null ? 'Not available' : value < 60 ? `${value.toFixed(1)} sec` : `${Math.floor(value / 60)}m ${(value % 60).toFixed(0)}s`
  const metric = (label: string, value: string, icon: React.ReactNode) => (
    <div className="rounded-xl border border-[#e7e9e9] bg-white p-3">
      <div className="flex items-center justify-between gap-2 text-[10px] text-[#737c80]"><span>{label}</span><span className="grid h-6 w-6 place-items-center rounded-lg bg-[#f1f2f3] text-[#42494d]">{icon}</span></div>
      <div className="mt-2 break-words text-sm font-semibold tracking-[-0.02em] text-[#202629]">{value}</div>
    </div>
  )
  return (
    <section aria-label="Usage and performance" className="flex flex-col gap-3">
      <div className="flex items-center justify-between px-1">
        <h2 className="inline-flex items-center gap-2 text-sm font-semibold text-[#202629]"><span className="grid h-7 w-7 place-items-center rounded-lg bg-[#252a2d] text-white"><Activity size={14} /></span> Usage &amp; performance</h2>
        <span className="text-[10px] text-[#8b9295]">Live data</span>
      </div>
      {!usage?.hasData ? (
        <div className="rounded-2xl border border-[#e6e8e8] bg-white p-4">
          <div className="text-xs font-semibold text-[#30383b]">Nothing to report yet</div>
          <p className="mt-1 text-[11px] leading-relaxed text-[#7b8488]">{error || 'Usage, costs, and run performance will appear after your first agent run.'}</p>
        </div>
      ) : (
        <>
          {error && <div role="status" className="rounded-xl border border-[#dfe3e5] bg-[#f1f2f3] px-3 py-2 text-[10px] leading-relaxed text-[#687175]">Usage refresh issue: {error}</div>}
          <div className="rounded-2xl border border-[#e6e8e8] bg-[#f7f8f8] p-3.5">
            <div className="mb-2 text-[10px] font-semibold uppercase tracking-[.1em] text-[#8b9295]">Today</div>
            <div className="grid grid-cols-2 gap-2">{metric('Total cost', money(usage.today.costUsd), <Coins size={13} />)}{metric('Tokens', count(usage.today.tokens), <Activity size={13} />)}</div>
          </div>
          <div className="grid grid-cols-2 gap-2">
            {metric('Success rate', usage.successRatePercent === null ? 'Not available' : `${usage.successRatePercent}%`, <Activity size={13} />)}
            {metric('Average run time', duration(usage.averageDurationSeconds), <Clock3 size={13} />)}
          </div>
          <div className="rounded-2xl border border-[#e6e8e8] bg-white p-3.5">
            <div className="text-[11px] font-medium text-[#737c80]">Top failure reasons</div>
            {usage.topFailureReasons.length ? <div className="mt-2 space-y-2">{usage.topFailureReasons.map((item) => <div key={item.reason} className="flex items-center justify-between gap-2 text-[11px]"><span className="truncate text-[#424a4e]">{item.reason}</span><span className="rounded-md bg-[#f1f2f3] px-2 py-0.5 font-semibold text-[#424a4e]">{item.count}</span></div>)}</div> : <p className="mt-1 text-[11px] text-[#7b8488]">No failures recorded</p>}
          </div>
          <div className="rounded-2xl border border-[#e6e8e8] bg-white p-3.5">
            <div className="text-[11px] font-medium text-[#737c80]">Model &amp; fallback</div>
            <div className="mt-2 flex items-start justify-between gap-3 text-[11px]"><span className="text-[#7b8488]">Most recently used</span><strong className="max-w-[60%] break-words text-right font-medium text-[#30383b]">{usage.modelUsed || 'Not available'}</strong></div>
            <div className="mt-2 flex items-center justify-between gap-3 text-[11px]"><span className="text-[#7b8488]">Total fallback takeovers</span><strong className="font-medium text-[#30383b]">{count(usage.fallbackTakeovers)}</strong></div>
            <div className="mt-2 text-[10px] text-[#9aa0a2]">Success rate: {usage.successfulRuns} PRs from {usage.finishedRuns} finished runs</div>
          </div>
          <div className="rounded-2xl border border-[#e6e8e8] bg-white p-3.5">
            <div className="flex items-center justify-between gap-2"><div className="text-[11px] font-medium text-[#737c80]">All pull requests</div><span className="rounded-md bg-[#f1f2f3] px-2 py-0.5 text-[10px] font-semibold text-[#424a4e]">{usage.pullRequests.length}</span></div>
            {usage.pullRequests.length ? <div className="mt-2 max-h-72 space-y-2 overflow-y-auto [scrollbar-width:thin]">{usage.pullRequests.map((pr) => <a key={`${pr.repository}-${pr.number}`} href={pr.url} target="_blank" rel="noreferrer" className="block rounded-xl border border-[#eceeee] bg-white p-2.5 text-left no-underline transition-colors hover:border-[#cfd4d6]"><span className="flex items-start justify-between gap-2"><span className="min-w-0 truncate text-[11px] font-medium text-[#30383b]">{pr.title}</span><ArrowUpRight size={12} className="shrink-0 text-[#7b8488]" /></span><span className="mt-1 block truncate text-[10px] text-[#687175]">{pr.repository} · #{pr.number}</span><span className="mt-1 block truncate text-[10px] text-[#8b9295]">{pr.ticketCode} · {pr.ticketTitle}</span><span className="mt-1 block text-[9px] text-[#a0a6a8]">{pr.createdAt ? new Date(pr.createdAt).toLocaleDateString() : 'Not available'}</span></a>)}</div> : <p className="mt-1 text-[11px] text-[#7b8488]">No pull requests created yet.</p>}
          </div>
        </>
      )}
    </section>
  )
}

function PageSkeleton({ page }: { page: Page }) {
  const bar = (className: string) => <div className={`animate-pulse rounded-lg bg-[#e9ecec] ${className}`} />
  const isPublic = page === 'landing' || page === 'auth'
  return (
    <div role="status" aria-live="polite" aria-label="Loading page" aria-busy="true" className="min-h-screen bg-[#f7f8f8] text-[#171a1c]">
      <span className="sr-only">Loading {page === 'new' ? 'new ticket form' : page === 'detail' ? 'ticket details' : page}…</span>
      {isPublic ? (
        <div className="mx-auto max-w-6xl px-5 py-7 sm:px-8">
          <div className="flex items-center justify-between">{bar('h-10 w-32')}{bar('h-9 w-28')}</div>
          <div className="mx-auto mt-20 max-w-3xl space-y-5 text-center sm:mt-28">
            {bar('mx-auto h-6 w-40 rounded-full')}{bar('mx-auto h-12 w-4/5 sm:h-16')}{bar('mx-auto h-5 w-3/5')}
            <div className="mx-auto flex flex-wrap justify-center gap-3 pt-4">{bar('h-11 w-36 rounded-full')}{bar('h-11 w-32 rounded-full')}</div>
          </div>
          <div className="mt-20 grid gap-4 sm:grid-cols-3">{[0, 1, 2].map((item) => <div key={item} className="rounded-2xl border border-[#e5e8e9] bg-white p-5">{bar('h-7 w-7')}{bar('mt-5 h-5 w-2/3')}{bar('mt-3 h-4 w-full')}{bar('mt-2 h-4 w-4/5')}</div>)}</div>
        </div>
      ) : (
        <div className="flex min-h-screen flex-col bg-[#f3f4f4]">
          <header className="flex h-14 items-center border-b border-[#e5e8e9] bg-white px-4">{bar('h-8 w-32')}</header>
          <div className="grid min-h-0 flex-1 md:grid-cols-[240px_minmax(0,1fr)] xl:grid-cols-[240px_minmax(0,1fr)_300px]">
            <aside className="hidden border-r border-[#e5e8e9] bg-[#f7f8f8] p-4 md:block">{bar('h-10 w-full')}{bar('mt-5 h-10 w-full')}{[0, 1, 2, 3, 4].map((item) => <div key={item}>{bar('mt-3 h-9 w-full')}</div>)}</aside>
            <main className="min-w-0 space-y-5 bg-white p-5 sm:p-8">
              {bar('h-5 w-28')}{bar('h-9 w-2/3')}{bar('h-4 w-1/2')}
              {page === 'new' || page === 'profile' || page === 'settings' ? <div className="mt-8 rounded-2xl border border-[#e5e8e9] bg-white p-5 sm:p-7">{bar('h-5 w-1/3')}{bar('mt-6 h-11 w-full')}{bar('mt-4 h-28 w-full')}{bar('mt-4 h-11 w-1/2')}{bar('mt-6 h-10 w-36')}</div> : <div className="grid gap-4 sm:grid-cols-2">{[0, 1, 2, 3].map((item) => <div key={item} className="rounded-2xl border border-[#e5e8e9] bg-white p-5">{bar('h-5 w-1/3')}{bar('mt-5 h-24 w-full')}{bar('mt-3 h-4 w-2/3')}</div>)}</div>}
            </main>
            <aside className="hidden border-l border-[#e5e8e9] bg-[#fbfcfc] p-4 xl:block">{bar('h-6 w-3/4')}{bar('mt-4 h-28 w-full')}{bar('mt-3 h-28 w-full')}</aside>
          </div>
        </div>
      )}
    </div>
  )
}

export function App() {
  const [page, setPage] = useState<Page>(() => {
    if (typeof window === 'undefined') return 'landing'
    const saved = window.sessionStorage.getItem('fixwell.page') as Page | null
    return saved && ['auth', 'landing', 'board', 'detail', 'new', 'settings', 'profile'].includes(saved) ? saved : 'landing'
  })
  const [sessionLoading, setSessionLoading] = useState(true)
  const [workspaceLoading, setWorkspaceLoading] = useState(false)
  const [rulesLoading, setRulesLoading] = useState(false)
  const [authMode, setAuthMode] = useState<'signin' | 'signup'>('signin')
  const [authNotice, setAuthNotice] = useState('')
  const [account, setAccount] = useState<Account | null>(null)
  const [tickets, setTickets] = useState<Ticket[]>([])
  const [repositories, setRepositories] = useState<Repository[]>([])
  const [serviceStatus, setServiceStatus] = useState<ServiceStatus | null>(null)
  const [usage, setUsage] = useState<UsageData | null>(null)
  const [usageError, setUsageError] = useState('')
  const [apiConnected, setApiConnected] = useState(false)
  const [apiError, setApiError] = useState('')
  const [runningTicket, setRunningTicket] = useState(false)
  const pendingRunStarts = useRef<Map<string, number>>(new Map())
  const loadedAccountId = useRef<number | null>(null)
  const [selectedId, setSelectedId] = useState<string>(() => typeof window === 'undefined' ? '' : window.sessionStorage.getItem('fixwell.ticket') ?? '')
  const [statusFilter, setStatusFilter] = useState<'All' | Status>(() => typeof window === 'undefined' ? 'All' : (window.sessionStorage.getItem('fixwell.filter') as 'All' | Status | null) ?? 'All')
  const [workspaceSection, setWorkspaceSection] = useState<WorkspaceSection>(() => typeof window === 'undefined' ? 'overview' : (window.sessionStorage.getItem('fixwell.section') as WorkspaceSection | null) ?? 'overview')
  const [searchQuery, setSearchQuery] = useState('')
  const [reply, setReply] = useState('')
  const [navOpen, setNavOpen] = useState(false)
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const [form, setForm] = useState({
    title: '',
    description: '',
    repositoryId: '',
  })
  const [formError, setFormError] = useState('')
  const [authForm, setAuthForm] = useState({ name: '', email: '', password: '' })
  const [profileName, setProfileName] = useState('')
  const [profileMessage, setProfileMessage] = useState('')
  const [passwordForm, setPasswordForm] = useState({ current: '', next: '' })
  const [repoDrafts, setRepoDrafts] = useState<Record<number, { branch: string; build: string; test: string }>>({})
  const [repoUrl, setRepoUrl] = useState('')
  const [repoAddMessage, setRepoAddMessage] = useState('')
  const [repoAccessUrl, setRepoAccessUrl] = useState('')
  const [addingRepository, setAddingRepository] = useState(false)
  const [refreshingRepos, setRefreshingRepos] = useState(false)
  const [githubSetupGuide, setGithubSetupGuide] = useState<GithubSetupGuide | null>(null)
  const [githubSetupMessage, setGithubSetupMessage] = useState<SetupNotice | null>(null)
  const [skippingSetup, setSkippingSetup] = useState(false)
  const [agentRules, setAgentRules] = useState<AgentRules>({ maxFixAttempts: 3 })
  const [rulesMessage, setRulesMessage] = useState('')
  const [savingRules, setSavingRules] = useState(false)

  const selected = tickets.find((t) => t.id === selectedId) ?? tickets[0] ?? EMPTY_TICKET
  const conversationMessages = selected.messages ?? []
  const ticketRepositories = repositories.filter((repository) => repository.isAvailable !== false)

  useEffect(() => {
    const onResize = () => {
      if (window.innerWidth >= 768) {
        setNavOpen(false)
        setSidebarOpen(false)
      }
    }
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])

  useEffect(() => {
    let active = true
    apiCall<AuthSession>('/auth/session').then((session) => {
      if (!active) return
      const savedPage = window.sessionStorage.getItem('fixwell.page') as Page | null
      const validPrivatePage = savedPage && ['board', 'detail', 'new', 'settings', 'profile'].includes(savedPage) ? savedPage : 'board'
      if (session.authenticated && session.user) { setAccount(session.user); setProfileName(session.user.name); setPage(validPrivatePage) }
      else {
        setAccount(null)
        setPage(savedPage === 'auth' ? 'auth' : 'landing')
        if (session.sessionExpired) setAuthNotice('Your previous session expired after the security update. Please sign in again.')
      }
    }).catch((error) => { if (active) { setAccount(null); setPage('landing'); setAuthNotice(error instanceof Error ? error.message : 'Could not check your sign-in session.') } })
      .finally(() => { if (active) setSessionLoading(false) })
    const params = new URLSearchParams(window.location.search)
    const githubState = params.get('github')
    if (githubState === 'cancelled') setGithubSetupMessage({ message: 'GitHub setup was canceled. You can safely try again.', action: 'connect' })
    else if (githubState === 'pending') setGithubSetupMessage({ message: 'Your organization needs to approve this GitHub App. After approval, check again to finish connecting.', action: 'connect' })
    else if (githubState === 'expired') setGithubSetupMessage({ message: 'This GitHub setup link expired. Start again to create a fresh secure link.', action: 'connect' })
    else if (githubState === 'not-authorized') setGithubSetupMessage({ message: 'GitHub did not confirm that the selected installation belongs to this app and account. Start again and choose the correct GitHub account.', action: 'connect' })
    else if (githubState === 'empty') setGithubSetupMessage({ message: 'GitHub connected, but no repositories were selected. Give the app access to at least one repository, then refresh.', action: 'manage' })
    else if (githubState === 'connected' && params.get('sync') === 'failed') setGithubSetupMessage({ message: 'GitHub connected, but repository sync did not finish. Try refreshing the repositories.', action: 'refresh' })
    else if (githubState === 'connected') setGithubSetupMessage({ message: 'GitHub connected and your allowed repositories are ready.', action: 'refresh' })
    if (githubState) window.history.replaceState({}, '', window.location.pathname)
    return () => { active = false }
  }, [])

  useEffect(() => { window.sessionStorage.setItem('fixwell.page', page) }, [page])
  useEffect(() => { if (selectedId) window.sessionStorage.setItem('fixwell.ticket', selectedId); else window.sessionStorage.removeItem('fixwell.ticket') }, [selectedId])
  useEffect(() => { window.sessionStorage.setItem('fixwell.filter', statusFilter) }, [statusFilter])
  useEffect(() => { window.sessionStorage.setItem('fixwell.section', workspaceSection) }, [workspaceSection])

  useEffect(() => {
    if (!account) { setGithubSetupGuide(null); return }
    let active = true
    apiCall<GithubSetupGuide>('/github/setup-guide').then((guide) => { if (active) setGithubSetupGuide(guide) }).catch((error) => {
      if (active) setGithubSetupMessage({ message: error instanceof Error ? error.message : 'Could not load GitHub setup.', action: 'connect' })
    })
    return () => { active = false }
  }, [account?.id])

  useEffect(() => {
    if (!account) { setWorkspaceLoading(false); loadedAccountId.current = null; return }
    let active = true
    const firstLoad = loadedAccountId.current !== account.id
    if (firstLoad) setWorkspaceLoading(true)
    const refresh = async () => {
      try {
        const latest = await apiCall<Ticket[]>('/tickets')
        const repoList = await apiCall<Repository[]>('/repositories')
        const status = await apiCall<ServiceStatus>('/status')
        if (active) {
          const now = Date.now()
          const visibleTickets = latest.map((ticket) => {
            const startedAt = pendingRunStarts.current.get(ticket.id)
            if (startedAt === undefined) return ticket
            if (ticket.status === 'Queued' && now - startedAt < 10000) {
              const hasPendingStep = ticket.steps.some((step) => step.label === 'queue' && step.status === 'running')
              return { ...ticket, status: 'Running' as const, steps: hasPendingStep ? ticket.steps : [...ticket.steps, { label: 'queue', detail: 'Retry accepted. Starting the agent…', duration: 'now', status: 'running' as const }] }
            }
            pendingRunStarts.current.delete(ticket.id)
            return ticket
          })
          setTickets(visibleTickets)
          setRepositories(repoList)
          setServiceStatus(status)
          setApiConnected(true)
          setApiError('')
          loadedAccountId.current = account.id
          setWorkspaceLoading(false)
          if (latest.length && (!selectedId || !latest.some((ticket) => ticket.id === selectedId))) setSelectedId(latest[0].id)
          else if (!latest.length) setSelectedId('')
          const ticketRepos = repoList.filter((repo) => repo.isAvailable !== false)
          setForm((current) => ticketRepos.some((repo) => String(repo.id) === current.repositoryId) ? current : { ...current, repositoryId: String(ticketRepos[0]?.id ?? '') })
        }
      } catch (error) {
        if (active) {
          if (firstLoad) setWorkspaceLoading(false)
          const expiredSession = error instanceof ApiError && error.status === 401
          setApiConnected(error instanceof ApiError && error.status === 429)
          setApiError(error instanceof Error ? error.message : 'API unavailable')
          if (expiredSession) {
            setAccount(null)
            setAuthMode('signin')
            setAuthNotice(error.message)
            setPage('landing')
          }
        }
      }
    }
    void refresh()
    const interval = window.setInterval(() => void refresh(), 5000)
    return () => { active = false; window.clearInterval(interval) }
  }, [account?.id, selectedId])

  useEffect(() => {
    if (!account) { setUsage(null); setUsageError(''); return }
    let active = true
    const refreshUsage = async () => {
      try {
        const latest = await apiCall<UsageData>('/usage')
        if (active) { setUsage(latest); setUsageError('') }
      } catch (error) {
        if (active) setUsageError(error instanceof Error ? error.message : 'Could not load usage data.')
      }
    }
    void refreshUsage()
    const interval = window.setInterval(() => void refreshUsage(), 30000)
    return () => { active = false; window.clearInterval(interval) }
  }, [account?.id])

  useEffect(() => {
    if (!account || page !== 'settings') return
    setRulesLoading(true)
    setRulesMessage('')
    apiCall<AgentRules>('/agent-rules').then(setAgentRules).catch((error) => setRulesMessage(error instanceof Error ? error.message : 'Could not load agent rules.')).finally(() => setRulesLoading(false))
  }, [account?.id, page])

  const navigate = (next: Page) => {
    if (!account && !['landing', 'auth'].includes(next)) { setAuthMode('signin'); setPage('auth'); return }
    setPage(next)
    setNavOpen(false)
    setSidebarOpen(false)
    if (next === 'landing') setAuthNotice('')
  }

  const openWorkspaceSection = (section: WorkspaceSection, filter: 'All' | Status) => {
    setWorkspaceSection(section)
    setStatusFilter(filter)
    navigate('board')
  }

  const setBoardFilter = (filter: 'All' | Status) => {
    setStatusFilter(filter)
    setWorkspaceSection(filter === 'Needs input' ? 'waiting' : filter === 'PR opened' ? 'review' : 'all')
  }

  const workspaceItems = [
    { id: 'overview' as const, label: 'Overview', filter: 'All' as const, icon: <House size={15} />, count: tickets.length },
    { id: 'all' as const, label: 'All tickets', filter: 'All' as const, icon: <ListTodo size={15} />, count: tickets.length },
    { id: 'waiting' as const, label: 'Waiting on you', filter: 'Needs input' as const, icon: <MessageSquareMore size={15} />, count: tickets.filter((ticket) => ticket.status === 'Needs input').length },
    { id: 'review' as const, label: 'Ready to review', filter: 'PR opened' as const, icon: <GitPullRequest size={15} />, count: tickets.filter((ticket) => ticket.status === 'PR opened').length },
  ]

  const handleAuth = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    setAuthNotice('')
    try {
      const result = await apiCall<Account>(authMode === 'signin' ? '/auth/login' : '/auth/signup', { method: 'POST', body: JSON.stringify(authMode === 'signin' ? { email: authForm.email, password: authForm.password } : authForm) })
      setAccount(result); setProfileName(result.name); setApiError(''); setPage('board')
    } catch (error) { setAuthNotice(error instanceof Error ? error.message : 'Could not authenticate.') }
  }

  const handleLogout = async () => {
    try { await apiCall('/auth/logout', { method: 'POST' }) } finally { setAccount(null); setTickets([]); setRepositories([]); setPage('landing'); setAuthNotice('You are signed out.') }
  }

  const connectGithub = async () => {
    try { const result = await apiCall<{ url: string }>('/github/connect'); window.location.assign(result.url) }
    catch (error) {
      const message = error instanceof Error ? error.message : 'Could not start GitHub connection.'
      setProfileMessage(message)
      setGithubSetupMessage({ message, action: 'connect' })
    }
  }

  const reloadGithubSetup = async () => {
    const guide = await apiCall<GithubSetupGuide>('/github/setup-guide')
    setGithubSetupGuide(guide)
    return guide
  }

  const skipGithubSetup = async () => {
    setSkippingSetup(true)
    try { setGithubSetupGuide(await apiCall<GithubSetupGuide>('/github/setup-guide/skip', { method: 'POST' })) }
    catch (error) { setGithubSetupMessage({ message: error instanceof Error ? error.message : 'Could not skip setup.', action: 'connect' }) }
    finally { setSkippingSetup(false) }
  }

  const retryGithubSetup = async () => {
    const action = githubSetupMessage?.action
    setGithubSetupMessage(null)
    if (action === 'manage') { await manageGithubAccess(); return }
    if (action === 'refresh') { await refreshGithubRepos(); return }
    await connectGithub()
  }

  const refreshGithubRepos = async () => {
    setRefreshingRepos(true)
    try {
      const result = await apiCall<{ repositories: Repository[]; count: number }>('/github/refresh', { method: 'POST' })
      setRepositories(result.repositories)
      setProfileMessage(`Repository access refreshed. ${result.count} GitHub ${result.count === 1 ? 'repository' : 'repositories'} available.`)
      const guide = await reloadGithubSetup()
      setGithubSetupMessage(guide.hasRepository ? null : { message: 'No repositories are currently allowed. Select at least one in GitHub, then refresh.', action: 'manage' })
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Could not refresh GitHub repositories.'
      if (error instanceof ApiError && error.status === 409) {
        if (account) setAccount({ ...account, githubConnected: false, githubAccount: null })
        setRepositories([])
        setProfileMessage('This Fixwell account is not connected to a GitHub installation. Connect GitHub, then refresh repositories.')
        setGithubSetupMessage({ message: 'This Fixwell account is not connected to a GitHub installation. Connect GitHub to choose repositories.', action: 'connect' })
      } else {
        setProfileMessage(message)
        setGithubSetupMessage({ message, action: 'refresh' })
      }
    } finally {
      setRefreshingRepos(false)
    }
  }

  const manageGithubAccess = async () => {
    if (!account?.githubConnected) {
      await connectGithub()
      return
    }
    try {
      const result = await apiCall<{ url: string }>('/github/manage')
      window.location.assign(result.url)
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Could not open GitHub access settings.'
      if (error instanceof ApiError && error.status === 409) {
        setAccount({ ...account, githubConnected: false, githubAccount: null })
        setRepositories([])
        setProfileMessage('No GitHub installation is connected to this Fixwell account. Connect GitHub to continue.')
        setGithubSetupMessage({ message: 'Connect GitHub to install the app and select repositories.', action: 'connect' })
      } else setProfileMessage(message)
    }
  }

  const addRepository = async (event: React.FormEvent) => {
    event.preventDefault()
    setAddingRepository(true)
    setRepoAddMessage('')
    setRepoAccessUrl('')
    try {
      const result = await apiCall<{ allowed: boolean; alreadyExists?: boolean; message: string; manageUrl?: string; repository?: Repository }>('/repositories/add', {
        method: 'POST',
        body: JSON.stringify({ github_url: repoUrl.trim() }),
      })
      if (!result.allowed) {
        setRepoAddMessage(result.message)
        setRepoAccessUrl(result.manageUrl || '')
        return
      }
      const addedRepository = result.repository
      if (addedRepository && !result.alreadyExists) {
        setRepositories((items) => [...items.filter((item) => item.id !== addedRepository.id), addedRepository])
        setRepoDrafts((items) => ({ ...items, [addedRepository.id]: { branch: addedRepository.defaultBranch, build: addedRepository.buildCommand, test: addedRepository.testCommand } }))
      }
      setRepoUrl('')
      setRepoAddMessage(result.message)
      const guide = await reloadGithubSetup()
      if (guide.hasRepository) setGithubSetupMessage(null)
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Could not add this GitHub repository.'
      if (error instanceof ApiError && error.status === 409) {
        if (account) setAccount({ ...account, githubConnected: false, githubAccount: null })
        setRepositories([])
        setRepoAddMessage('Connect GitHub first, then retry adding this repository.')
        setGithubSetupMessage({ message: 'Connect GitHub to install the app and select repositories.', action: 'connect' })
      } else setRepoAddMessage(message)
    } finally {
      setAddingRepository(false)
    }
  }

  const saveProfile = async (event: React.FormEvent) => {
    event.preventDefault()
    try { const updated = await apiCall<Account>('/profile', { method: 'PATCH', body: JSON.stringify({ name: profileName }) }); setAccount(updated); setProfileMessage('Profile saved.') }
    catch (error) { setProfileMessage(error instanceof Error ? error.message : 'Could not save profile.') }
  }

  const changePassword = async (event: React.FormEvent) => {
    event.preventDefault()
    try { await apiCall('/profile/password', { method: 'POST', body: JSON.stringify({ current_password: passwordForm.current, new_password: passwordForm.next }) }); setProfileMessage('Password updated. Sign in again with the new password.'); setAccount(null); setPage('auth'); setPasswordForm({ current: '', next: '' }) }
    catch (error) { setProfileMessage(error instanceof Error ? error.message : 'Could not update password.') }
  }

  const logoutAllDevices = async () => {
    if (!window.confirm('Sign out of Fixwell on every device? You will need to sign in again here.')) return
    try {
      await apiCall('/auth/logout-all', { method: 'POST' })
      setAccount(null); setTickets([]); setRepositories([]); setPage('landing')
      setAuthNotice('You have been signed out on all devices.')
    } catch (error) {
      setProfileMessage(error instanceof Error ? error.message : 'Could not sign out all devices.')
    }
  }

  const saveRepository = async (repository: Repository) => {
    const draft = repoDrafts[repository.id]
    if (!draft) return
    try {
      const updated = await apiCall<Repository>(`/repositories/${repository.id}`, { method: 'PATCH', body: JSON.stringify({ default_branch: draft.branch, build_command: draft.build, test_command: draft.test }) })
      setRepositories((items) => items.map((item) => item.id === updated.id ? updated : item)); setProfileMessage(`${updated.name} settings saved.`)
    } catch (error) { setProfileMessage(error instanceof Error ? error.message : 'Could not update repository.') }
  }

  const saveAgentRules = async (event: React.FormEvent) => {
    event.preventDefault()
    setSavingRules(true)
    setRulesMessage('')
    try {
      const saved = await apiCall<AgentRules>('/agent-rules', { method: 'PATCH', body: JSON.stringify({ max_fix_attempts: agentRules.maxFixAttempts }) })
      setAgentRules(saved)
      setRulesMessage('Rules saved. New ticket runs use these settings.')
    } catch (error) {
      setRulesMessage(error instanceof Error ? error.message : 'Could not save agent rules.')
    } finally {
      setSavingRules(false)
    }
  }

  const disconnectGithub = async () => {
    try { await apiCall('/github/disconnect', { method: 'POST' }); if (account) setAccount({ ...account, githubConnected: false, githubAccount: null }); setRepositories([]); setProfileMessage('GitHub disconnected.') }
    catch (error) { setProfileMessage(error instanceof Error ? error.message : 'Could not disconnect GitHub.') }
  }

  const openDetail = (ticket: Ticket) => {
    setSelectedId(ticket.id)
    setPage('detail')
    setSidebarOpen(false)
  }

  const handleCreateTicket = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!form.title.trim() || !form.description.trim()) {
      setFormError('Please enter both a ticket title and a description of what needs changing.')
      return
    }
    if (!form.repositoryId || !ticketRepositories.some((repository) => String(repository.id) === form.repositoryId)) {
      setFormError('Connect GitHub and allow a repository before creating a ticket.')
      return
    }
    setFormError('')
    try {
      const newTicket = await apiCall<Ticket>('/tickets', {
        method: 'POST',
        body: JSON.stringify({ title: form.title.trim(), description: form.description.trim(), repository_id: Number(form.repositoryId) }),
      })
      setTickets((previous) => [newTicket, ...previous.filter((ticket) => ticket.id !== newTicket.id)])
      setSelectedId(newTicket.id)
      setForm({ title: '', description: '', repositoryId: String(ticketRepositories[0]?.id ?? '') })
      setPage('detail')
    } catch (error) {
      setFormError(error instanceof Error ? error.message : 'Could not create ticket. Check that the API is running.')
    }
  }

  const handleReplySubmit = async (e?: React.FormEvent) => {
    e?.preventDefault()
    if (!reply.trim()) return
    try {
      if (selected.status === 'Needs input') {
        const result = await apiCall<{ queued: boolean; ticket: Ticket }>(`/tickets/${encodeURIComponent(selected.id)}/reply`, { method: 'POST', body: JSON.stringify({ answer: reply.trim() }) })
        setTickets((previous) => previous.map((ticket) => ticket.id === result.ticket.id ? result.ticket : ticket))
        setReply('')
      } else {
        setApiError('Replies are available when the agent is waiting for clarification.')
      }
    } catch (error) {
      setApiError(error instanceof Error ? error.message : 'Could not send reply.')
    }
  }

  const handleRunTicket = async () => {
    if (!selected) return
    const previous = selected
    pendingRunStarts.current.set(selected.id, Date.now())
    setTickets((items) => items.map((ticket) => ticket.id === selected.id
      ? { ...ticket, status: 'Running', time: 'Just now', steps: [...ticket.steps, { label: 'queue', detail: 'Retry submitted. Waiting for the agent worker…', duration: 'now', status: 'running' }] }
      : ticket))
    setApiError('')
    setRunningTicket(true)
    try {
      await apiCall(`/tickets/${encodeURIComponent(selected.id)}/run`, { method: 'POST' })
      setApiError('')
    } catch (error) {
      pendingRunStarts.current.delete(selected.id)
      setTickets((items) => items.map((ticket) => ticket.id === previous.id ? previous : ticket))
      setApiError(error instanceof Error ? error.message : 'Could not start the run.')
    } finally {
      setRunningTicket(false)
    }
  }

  const filteredTickets = tickets.filter((t) => {
    const matchesStatus = statusFilter === 'All' || t.status === statusFilter
    const q = searchQuery.trim().toLowerCase()
    const matchesSearch =
      !q ||
      t.title.toLowerCase().includes(q) ||
      t.id.toLowerCase().includes(q) ||
      t.repo.toLowerCase().includes(q)
    return matchesStatus && matchesSearch
  })

  if (sessionLoading || (account && workspaceLoading) || (account && page === 'settings' && rulesLoading)) {
    return <PageSkeleton page={page} />
  }

  if (page === 'auth') {
    return (
      <div className="min-h-screen bg-[#f3f4f4] text-[#171a1c] px-4 py-6 sm:px-8 sm:py-10 flex flex-col">
        <header className="mx-auto flex w-full max-w-6xl items-center justify-between">
          <BrandLogo onClick={() => navigate('landing')} />
          <button type="button" onClick={() => navigate('landing')} className="text-xs font-medium text-[#687175] hover:text-[#171a1c] bg-transparent border-0 cursor-pointer">Back to home</button>
        </header>
        <main className="mx-auto my-auto grid w-full max-w-5xl overflow-hidden rounded-[28px] border border-[#dfe3e5] bg-white shadow-[0_20px_70px_rgba(23,26,28,.08)] md:grid-cols-[1fr_.9fr]">
          <section className="hidden min-h-[600px] flex-col justify-between bg-[#171a1c] p-10 text-white md:flex">
            <div><span className="grid h-10 w-10 place-items-center rounded-xl bg-white/10"><Code2 size={19} /></span><p className="mt-8 text-[10px] font-semibold uppercase tracking-[.16em] text-[#aeb5b8]">Fixwell workspace</p><h1 className="nv-serif mt-4 text-5xl leading-[1.05]">Small fixes.<br/><span className="nv-serif-italic">Thoughtfully shipped.</span></h1><p className="mt-5 max-w-sm text-sm leading-relaxed text-[#c4c9cb]">A calm place to turn website requests into tested pull requests, with every step visible.</p></div>
            <div className="flex items-center gap-2 text-xs text-[#aeb5b8]"><LockKeyhole size={14} /> Private workspace · account-scoped tickets and repositories</div>
          </section>
          <section className="flex min-h-[600px] flex-col justify-center p-6 sm:p-10 lg:p-14">
            <div className="mb-8 md:hidden"><span className="grid h-10 w-10 place-items-center rounded-xl bg-[#171a1c] text-white"><Code2 size={19} /></span></div>
            <div className="mb-7"><div className="text-[10px] font-semibold uppercase tracking-[.15em] text-[#697276]">{authMode === 'signin' ? 'Welcome back' : 'Get started'}</div><h2 className="nv-serif mt-3 text-3xl">{authMode === 'signin' ? 'Sign in to Fixwell' : 'Create your account'}</h2><p className="mt-2 text-sm leading-relaxed text-[#687175]">{authMode === 'signin' ? 'Pick up where your team left off.' : 'Start reviewing small fixes with confidence.'}</p></div>
            <div className="mb-6 grid grid-cols-2 rounded-xl bg-[#f1f2f3] p-1"><button type="button" onClick={() => setAuthMode('signin')} className={`h-10 rounded-lg border-0 text-xs font-semibold cursor-pointer ${authMode === 'signin' ? 'bg-white text-[#171a1c] shadow-sm' : 'bg-transparent text-[#747d81]'}`}>Sign in</button><button type="button" onClick={() => setAuthMode('signup')} className={`h-10 rounded-lg border-0 text-xs font-semibold cursor-pointer ${authMode === 'signup' ? 'bg-white text-[#171a1c] shadow-sm' : 'bg-transparent text-[#747d81]'}`}>Sign up</button></div>
            <form onSubmit={handleAuth} className="space-y-4">
              {authNotice && <div role="alert" className="rounded-xl border border-[#dfe3e5] bg-[#f1f2f3] px-3.5 py-3 text-xs text-[#42494d]">{authNotice}</div>}
          {authMode === 'signup' && <label className="block text-xs font-semibold">Name<input required autoComplete="name" value={authForm.name} onChange={(e) => setAuthForm({ ...authForm, name: e.target.value })} placeholder="Your name" className="mt-2 h-12 w-full rounded-xl border border-[#dfe3e5] bg-[#f8f9f9] px-4 text-sm font-normal outline-none focus:border-[#171a1c]" /></label>}
              <label className="block text-xs font-semibold">Email address<input required type="email" autoComplete="email" value={authForm.email} onChange={(e) => setAuthForm({ ...authForm, email: e.target.value })} placeholder="you@company.com" className="mt-2 h-12 w-full rounded-xl border border-[#dfe3e5] bg-[#f8f9f9] px-4 text-sm font-normal outline-none focus:border-[#171a1c]" /></label>
              <label className="block text-xs font-semibold">Password<input required type="password" minLength={8} value={authForm.password} onChange={(e) => setAuthForm({ ...authForm, password: e.target.value })} autoComplete={authMode === 'signin' ? 'current-password' : 'new-password'} placeholder="At least 8 characters" className="mt-2 h-12 w-full rounded-xl border border-[#dfe3e5] bg-[#f8f9f9] px-4 text-sm font-normal outline-none focus:border-[#171a1c]" /></label>
              <button type="submit" className="mt-2 inline-flex h-12 w-full items-center justify-center gap-2 rounded-xl bg-[#171a1c] text-xs font-semibold text-white hover:bg-[#303438] border-0 cursor-pointer">{authMode === 'signin' ? 'Sign in' : 'Create account'} <ArrowRight size={14} /></button>
            </form>
            <p className="mt-5 text-center text-[11px] leading-relaxed text-[#8b9295]">Your password is stored as a salted hash. Sessions use an httpOnly cookie.</p>
          </section>
        </main>
      </div>
    )
  }

  if (page === 'landing') {
    return (
      <div className="min-h-screen bg-white text-[#171a1c]">
        {authNotice && <div role="status" className="fixed right-5 top-5 z-50 rounded-xl bg-[#171a1c] px-4 py-3 text-xs font-medium text-white shadow-xl">{authNotice}</div>}
        {/* Floating Dark Pill Navbar */}
        <div className="nv-nav-wrap">
          <header className="nv-nav">
            <BrandLogo onClick={() => navigate('landing')} />
            <nav className="hidden md:flex items-center gap-5 text-[13px] text-stone-300">
              <a href="#how" className="hover:text-white transition-colors">How it works</a>
              <a href="#fixes" className="hover:text-white transition-colors">What it can fix</a>
              <a href="#safety" className="hover:text-white transition-colors">Safety</a>
              <button
                type="button"
                onClick={() => navigate('board')}
                className="hover:text-white transition-colors bg-transparent border-0 text-stone-300 cursor-pointer"
              >
                Dashboard
              </button>
            </nav>
            <div className="hidden md:flex items-center gap-2">
              {account ? <><button type="button" onClick={() => navigate('profile')} className="nv-pill-btn nv-pill-outline-dark !h-9 !px-4 !text-[10px]">{account.name}</button><button type="button" onClick={handleLogout} className="nv-pill-btn nv-pill-primary !h-9 !px-4 !text-[10px]">Sign out</button></> : <><button type="button" onClick={() => { setAuthMode('signin'); navigate('auth') }} className="nv-pill-btn nv-pill-outline-dark !h-9 !px-4 !text-[10px]">Log in</button><button
                type="button"
                onClick={() => { setAuthMode('signup'); navigate('auth') }}
                className="nv-pill-btn nv-pill-primary !h-9 !px-4 !text-[10px]"
              >
                <span className="nv-dot nv-dot-white" />
                Sign up
              </button></>}
            </div>
            <button
              type="button"
              aria-label="Toggle menu"
              onClick={() => setNavOpen(!navOpen)}
              className="md:hidden inline-flex items-center justify-center w-9 h-9 rounded-full bg-white/10 text-white border border-white/15"
            >
              {navOpen ? <X size={17} /> : <Menu size={17} />}
            </button>
          </header>

          {navOpen && (
            <div className="md:hidden mt-2 rounded-2xl bg-[#140f0d] border border-white/10 p-4 flex flex-col gap-3 text-sm text-stone-200 shadow-xl">
              <a
                href="#how"
                onClick={() => setNavOpen(false)}
                className="px-2 py-1.5 hover:text-white"
              >
                How it works
              </a>
              <a href="#fixes" onClick={() => setNavOpen(false)} className="px-2 py-1.5 hover:text-white">What it can fix</a>
              <a href="#safety" onClick={() => setNavOpen(false)} className="px-2 py-1.5 hover:text-white">Safety</a>
              <button
                type="button"
                onClick={() => { setAuthMode('signin'); navigate('auth') }}
                className="text-left px-2 py-1.5 hover:text-white bg-transparent border-0 text-stone-200"
              >
                Sign in
              </button>
              <button
                type="button"
                onClick={() => { setAuthMode('signup'); navigate('auth') }}
                className="nv-pill-btn nv-pill-primary w-full"
              >
                Sign up
              </button>
              <button
                type="button"
                onClick={() => navigate('board')}
                className="text-left px-2 py-1.5 hover:text-white bg-transparent border-0 text-stone-200"
              >
                Dashboard
              </button>
              <button
                type="button"
                onClick={() => navigate('board')}
                className="nv-pill-btn nv-pill-primary w-full"
              >
                <span className="nv-dot nv-dot-white" />
                Open dashboard
              </button>
            </div>
          )}
        </div>

        {/* Hero Section */}
        <section className="nv-hero-section">
          <div className="nv-hero-card">
            <div className="nv-hero-glow" />
            <div className="relative z-10 max-w-3xl mx-auto">
              <div className="nv-eyebrow nv-eyebrow-dark mb-6">
                <span className="nv-dot" />
                Website Fix Coding Agent
              </div>
              <h1 className="nv-serif text-5xl sm:text-6xl md:text-[74px] leading-[0.98] tracking-tight text-white mb-6">
                Small fixes.
                <br />
                <span className="nv-serif-italic">Thoughtfully shipped.</span>
              </h1>
              <p className="text-sm sm:text-base text-stone-300 max-w-xl mx-auto leading-relaxed mb-8">
                Create a ticket like “Change the footer year.” Our agent searches your repo, reads
                files before editing, runs your build and tests in an isolated container, and opens
                a pull request for your review.
              </p>
              <div className="flex flex-wrap items-center justify-center gap-3">
                <button
                  type="button"
                  onClick={() => navigate('board')}
                  className="nv-pill-btn nv-pill-primary"
                >
                  <span className="nv-dot nv-dot-white" />
                  Open dashboard
                  <ArrowRight size={14} />
                </button>
                <a href="#how" className="nv-pill-btn nv-pill-outline-dark">
                  <span className="nv-dot" />
                  How it works
                </a>
              </div>
            </div>

            <div className="relative z-10 mt-12 pt-5 border-t border-white/10 flex flex-col sm:flex-row items-center justify-between gap-2 text-[10px] tracking-[0.14em] uppercase text-stone-400">
              <span>Built for tiny website tasks</span>
              <span className="hidden sm:inline text-[#171a1c]">•</span>
              <span>Never merges or pushes to main</span>
            </div>
          </div>
        </section>

        {/* 4-Column Metric Strip */}
        <section className="max-w-[1440px] mx-auto px-5 mt-12">
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
            {[
              usage?.averageFixToPrSeconds !== null && usage?.averageFixToPrSeconds !== undefined
                ? { stat: usage.averageFixToPrSeconds < 45 ? '< 45s' : `${Math.round(usage.averageFixToPrSeconds)}s`, label: 'Average fix-to-PR time' }
                : { stat: 'Human review', label: 'on every PR' },
              { stat: '100%', label: 'Isolated Docker container runs' },
              { stat: '3 max', label: 'Fix attempts per ticket' },
              { stat: '0', label: 'Direct pushes to main' },
            ].map((item) => (
              <div
                key={item.label}
                className="rounded-2xl border border-[#e5e8e9] bg-white p-6 flex flex-col justify-between min-h-[140px]"
              >
                <span className="nv-dot" />
                <div className="mt-4">
                  <div className="nv-serif text-4xl sm:text-5xl text-[#171a1c]">{item.stat}</div>
                  <p className="text-xs text-[#687175] mt-2">{item.label}</p>
                </div>
              </div>
            ))}
          </div>
        </section>

        <section id="fixes" className="max-w-[1440px] mx-auto px-5 py-16 scroll-mt-24">
          <div className="text-center max-w-2xl mx-auto mb-9">
            <div className="nv-eyebrow nv-eyebrow-light mb-4"><span className="nv-dot" />What it can fix</div>
            <h2 className="nv-serif text-3xl sm:text-4xl text-[#171a1c]">Small website changes, <span className="nv-serif-italic">ready to review.</span></h2>
          </div>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            {[
              ['Update content', 'Change a footer year, phone number, link, or short piece of copy.'],
              ['Tidy a layout', 'Adjust spacing, alignment, or a small responsive detail.'],
              ['Fix a visual detail', 'Correct a color, button label, or image reference.'],
              ['Add a small file', 'Create a new file when your ticket clearly asks for one.'],
            ].map(([title, description]) => <article key={title} className="rounded-2xl border border-[#e5e8e9] bg-white p-5"><span className="nv-dot" /><h3 className="mt-4 text-sm font-semibold text-[#202629]">{title}</h3><p className="mt-2 text-xs leading-relaxed text-[#687175]">{description}</p></article>)}
          </div>
        </section>

        {/* How It Works: 01 / 02 / 03 */}
        <section id="how" className="max-w-[1440px] mx-auto px-5 py-20">
          <div className="text-center max-w-2xl mx-auto mb-12">
            <div className="nv-eyebrow nv-eyebrow-light mb-5">
              <span className="nv-dot" />
              How it works
            </div>
            <h2 className="nv-serif text-4xl sm:text-5xl text-[#171a1c] leading-tight">
              From ticket to <span className="nv-serif-italic">pull request.</span>
            </h2>
            <p className="text-sm text-[#687175] mt-3">
              Every change is scoped, tested in a fresh container, and handed back to a human for
              final approval.
            </p>
          </div>

          <div className="grid md:grid-cols-3 gap-5">
            {[
              {
                num: '01',
                title: 'Ticket',
                desc: 'Describe the change in plain English. If anything is ambiguous, the agent pauses and asks instead of guessing.',
              },
              {
                num: '02',
                title: 'Agent',
                desc: 'Searches the repo, reads files before editing, and runs your build and test suite inside a secret-free container.',
              },
              {
                num: '03',
                title: 'Pull Request',
                desc: 'Opens a clean PR only when build and tests pass, complete with step logs, token usage, and cost.',
              },
            ].map((step) => (
              <div key={step.num} className="nv-step-card">
                <div className="nv-step-header">
                  <span className="nv-step-num">{step.num}</span>
                </div>
                <div className="p-6">
                  <h3 className="text-base font-semibold text-[#171a1c]">{step.title}</h3>
                  <p className="text-xs leading-relaxed text-[#687175] mt-2">{step.desc}</p>
                </div>
              </div>
            ))}
          </div>
        </section>

        <section id="safety" className="max-w-[1440px] mx-auto px-5 pb-16 scroll-mt-24">
          <div className="rounded-3xl border border-[#e5e8e9] bg-[#f7f8f8] px-6 py-9 sm:px-10 sm:py-12">
            <div className="nv-eyebrow nv-eyebrow-light mb-4"><span className="nv-dot" />Safety by default</div>
            <div className="grid gap-6 md:grid-cols-[.8fr_1.2fr] md:items-end">
              <div><h2 className="nv-serif text-3xl sm:text-4xl leading-tight text-[#171a1c]">You stay in <span className="nv-serif-italic">control.</span></h2><p className="mt-3 max-w-md text-sm leading-relaxed text-[#687175]">Every change is checked and handed back as a pull request for your review.</p></div>
              <div className="grid gap-3 sm:grid-cols-2"><div className="rounded-xl border border-[#e5e8e9] bg-white p-4 text-xs text-[#42494d]">The agent works on a new branch.</div><div className="rounded-xl border border-[#e5e8e9] bg-white p-4 text-xs text-[#42494d]">Build and tests must pass before a PR opens.</div><div className="rounded-xl border border-[#e5e8e9] bg-white p-4 text-xs text-[#42494d]">It asks you when a request is unclear.</div><div className="rounded-xl border border-[#e5e8e9] bg-white p-4 text-xs text-[#42494d]">You decide whether to merge the PR.</div></div>
            </div>
          </div>
        </section>

        {/* Bottom CTA Banner */}
        <section className="max-w-[1440px] mx-auto px-5 pb-16">
          <div className="rounded-3xl bg-[#140f0d] text-white px-6 py-12 text-center border border-white/10">
            <h2 className="nv-serif text-3xl sm:text-4xl mb-3">
              Ready to hand off the <span className="nv-serif-italic">small stuff?</span>
            </h2>
            <p className="text-xs sm:text-sm text-stone-300 max-w-md mx-auto mb-6">
              Inspect the live ticket board, review an agent run, or submit a new fix request.
            </p>
            <button
              type="button"
              onClick={() => navigate('board')}
              className="nv-pill-btn nv-pill-primary"
            >
              <span className="nv-dot nv-dot-white" />
              Open dashboard
              <ArrowUpRight size={14} />
            </button>
          </div>
        </section>

        {/* Minimal Footer */}
        <footer className="max-w-[1440px] mx-auto px-5 py-6 border-t border-[#e5e8e9] flex flex-col sm:flex-row items-center justify-between gap-3 text-xs text-[#687175]">
          <div className="flex items-center gap-2 font-semibold text-[#171a1c]">
            <span className="w-5 h-5 rounded-md bg-[#171a1c] text-white grid place-items-center">
              <Code2 size={12} />
            </span>
            fixwell<span className="text-[#171a1c]">.</span>
          </div>
          <span>Local POC · Constrained Website Fix Coding Agent</span>
        </footer>
      </div>
    )
  }

  // 3-Column Light Workspace (matching the reference screenshot)
  return (
    <div className="flex h-dvh min-h-[100svh] flex-col overflow-hidden bg-[#f3f4f4] text-[#171a1c]">
      {/* Top Global Bar */}
      <header className="relative z-30 flex h-14 shrink-0 items-center justify-between gap-3 border-b border-[#e5e8e9] bg-white px-3 sm:gap-4 sm:px-6">
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={() => setSidebarOpen(true)}
            className="md:hidden p-1.5 rounded-lg border border-[#e5e8e9] text-[#171a1c] bg-white"
            aria-label="Open sidebar"
          >
            <Menu size={16} />
          </button>
          <button
            type="button"
            onClick={() => navigate('landing')}
            className="flex md:hidden items-center gap-2 text-sm font-semibold text-[#171a1c] bg-transparent border-0 p-0 cursor-pointer"
          >
            <span className="w-6 h-6 rounded-md bg-[#171a1c] text-white grid place-items-center">
              <Code2 size={13} />
            </span>
            <span className="hidden sm:inline">fixwell.</span>
          </button>
        </div>

        {/* Centered Search Pill */}
        <div className="mx-auto min-w-0 flex-1 max-w-md">
          <div className="relative flex items-center">
            <Search size={14} className="absolute left-3.5 text-[#8b9295]" />
            <input
              value={searchQuery}
              onChange={(e) => {
                setSearchQuery(e.target.value)
                if (page !== 'board') setPage('board')
              }}
              placeholder="Search tickets or repos…"
              className="w-full min-w-0 h-9 pl-9 pr-12 rounded-full bg-[#f7f8f8] border border-[#e5e8e9] text-xs text-[#171a1c] placeholder:text-[#8b9295] focus:outline-none focus:border-[#171a1c] focus:bg-white"
            />
            <span className="hidden sm:inline-block absolute right-3 text-[10px] text-[#8b9295] font-medium">
              ⌘K
            </span>
          </div>
        </div>

        {/* Right User Avatar */}
        <div className="flex items-center gap-2">
          <button type="button" aria-label="Open profile" onClick={() => navigate('profile')} className="w-8 h-8 rounded-full bg-[#eef0f1] text-[#42494d] text-xs font-semibold grid place-items-center border border-[#dfe3e5] cursor-pointer">
            {(account?.name || 'U').split(/\s+/).slice(0, 2).map((part) => part[0]).join('').toUpperCase()}
          </button>
        </div>
      </header>

      {/* 3-Column Body */}
      <div className="relative flex min-h-0 flex-1 overflow-hidden">
        {sidebarOpen && (
          <div
            className="fixed inset-0 bg-black/30 z-30 md:hidden"
            onClick={() => setSidebarOpen(false)}
          />
        )}

        {/* Workspace Navigation */}
        <aside className={`absolute inset-y-0 left-0 z-40 flex h-full min-h-0 w-[268px] flex-col overflow-y-auto overscroll-contain border-r border-[#e5e8e9] bg-[#f7f8f8] px-4 py-5 [scrollbar-width:thin] transition-transform duration-200 md:static md:h-full md:overflow-y-auto ${sidebarOpen ? 'translate-x-0' : '-translate-x-full md:translate-x-0'}`}>
          <button type="button" onClick={() => navigate('landing')} aria-label="Go to Fixwell landing page" className="mb-3 flex items-center gap-3 rounded-xl border-0 bg-transparent px-2 py-1 text-left cursor-pointer hover:bg-white/70 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#171a1c]">
            <span className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-[#171a1c] text-white"><PanelsTopLeft size={17} /></span>
            <span className="min-w-0"><span className="block text-sm font-semibold tracking-[-0.02em] text-[#202629]">fixwell<span className="text-[#171a1c]">.</span></span><span className="mt-0.5 block text-[10px] text-[#8b9295]">Fixes, ready for review</span></span>
          </button>
          <button type="button" onClick={() => navigate('new')} className="mb-6 flex h-10 w-full shrink-0 items-center justify-center gap-2 rounded-xl border-0 bg-[#171a1c] text-xs font-semibold text-white shadow-[0_3px_8px_rgba(23,26,28,.12)] transition-colors hover:bg-[#30373a] cursor-pointer"><Plus size={15} /> Create ticket</button>

          <div className="px-2 mb-2 text-[10px] font-semibold uppercase tracking-[.12em] text-[#92999c]">Workspace</div>
          <nav aria-label="Workspace" className="mb-5 shrink-0 space-y-1">
            {workspaceItems.map((item) => {
              const active = workspaceSection === item.id
              return <button key={item.id} type="button" aria-current={active ? 'page' : undefined} onClick={() => openWorkspaceSection(item.id, item.filter)} className={`relative flex w-full items-center gap-3 rounded-xl border px-3 py-2.5 text-xs font-medium transition-colors cursor-pointer ${active ? 'border-[#dfe3e5] bg-white text-[#202629] shadow-[0_1px_2px_rgba(20,24,28,.05)]' : 'border-transparent bg-transparent text-[#697276] hover:bg-white/70'}`}>
                <span className={active ? 'text-[#171a1c]' : 'text-[#899195]'}>{item.icon}</span><span className="flex-1 text-left">{item.label}</span>{item.count > 0 && <span className={`grid min-w-5 h-5 place-items-center rounded-md px-1 text-[10px] font-semibold ${active ? 'bg-[#171a1c] text-white' : 'bg-[#eef0f1] text-[#697276]'}`}>{item.count}</span>}
              </button>
            })}
          </nav>

          <div className="flex items-center justify-between px-2 mb-2"><span className="text-[10px] font-semibold uppercase tracking-[.12em] text-[#92999c]">Recent tickets</span><span className="text-[10px] text-[#a0a6a8]">{tickets.length}</span></div>
          <div aria-label="Recent tickets" className="min-h-0 flex-1 space-y-1 overflow-y-auto overscroll-contain [scrollbar-gutter:stable] [scrollbar-width:thin]">
            {tickets.map((t) => { const active = page === 'detail' && selected.id === t.id; return <button key={t.id} type="button" onClick={() => openDetail(t)} className={`w-full text-left flex items-start gap-2.5 px-2.5 py-2 rounded-xl border cursor-pointer transition-colors ${active ? 'bg-white border-[#e3e6e7] shadow-[0_1px_2px_rgba(20,24,28,.04)]' : 'bg-transparent border-transparent hover:bg-white/75'}`}>
              <span className={`mt-1.5 h-2 w-2 rounded-full shrink-0 ${t.status === 'PR opened' ? 'bg-emerald-500' : t.status === 'Needs input' ? 'bg-[#171a1c]' : t.status === 'Running' ? 'bg-[#697276]' : t.status === 'Failed' ? 'bg-rose-500' : 'bg-[#adb4b6]'}`} />
              <span className="min-w-0 flex-1"><span className={`block truncate text-[11px] ${active ? 'font-semibold text-[#30383b]' : 'font-medium text-[#566064]'}`}>{t.title}</span><span className="mt-1 flex items-center justify-between gap-2"><span className="text-[9px] text-[#9aa0a2]">{t.id} · {t.time}</span><span className="text-[9px] text-[#858d90]">{t.status}</span></span></span>
            </button> })}
          </div>
          <div className="mt-auto pt-4 border-t border-[#e5e8e9]">
            <button type="button" onClick={() => navigate('settings')} className={`w-full flex items-center gap-3 px-3 py-2.5 rounded-xl text-xs font-medium border cursor-pointer transition-colors ${page === 'settings' ? 'bg-white border-[#e3e6e7] text-[#202629]' : 'bg-transparent border-transparent text-[#697276] hover:bg-white/70'}`}><ShieldCheck size={15} /><span className="flex-1 text-left">How your agent works</span><ArrowRight size={12} className="text-[#a3aaac]" /></button>
            <div className="mt-3 flex items-center gap-2">
              <button type="button" onClick={() => navigate('profile')} aria-label="Open profile" title="Open profile" className="flex min-w-0 flex-1 items-center gap-2.5 rounded-xl border-0 bg-transparent px-2.5 py-2 text-left hover:bg-white/70 cursor-pointer">
                <span className="grid h-7 w-7 shrink-0 place-items-center rounded-full bg-[#e9ebec] text-[9px] font-bold text-[#4a5357]">{(account?.name || 'U').split(/\s+/).slice(0, 2).map((part) => part[0]).join('').toUpperCase()}</span>
                <span className="min-w-0 flex-1"><span className="block truncate text-[10px] font-semibold text-[#485155]">{account?.name}</span><span className="block truncate text-[9px] text-[#92999c]">{account?.email}</span></span>
              </button>
              <button type="button" onClick={() => { if (window.confirm('Sign out of Fixwell?')) void handleLogout() }} aria-label="Sign out" title="Sign out" className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-transparent bg-transparent text-[#697276] hover:border-[#dfe3e5] hover:bg-white hover:text-[#171a1c] cursor-pointer"><LogOut size={14} /></button>
            </div>
          </div>
        </aside>
        {/* Center Main Workspace (#FFFFFF) */}
        <main className={`flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto overscroll-contain [scrollbar-gutter:stable] ${page === 'new' || (page === 'detail' && selected.status === 'Needs input') ? 'bg-[#f3f4f4]' : 'bg-white'}`}>
          {(!apiConnected || apiError) && <div className={`mx-5 mt-4 rounded-xl border px-4 py-3 text-xs ${apiConnected ? 'border-[#dfe3e5] bg-white text-[#4d575b]' : 'border-[#d7dadd] bg-[#eef0f1] text-[#41494d]'}`} role="status">{apiConnected ? apiError : 'The API is unavailable. Start Docker Compose and refresh to load your account data.'}</div>}
          {/* Ticket Overview Dashboard */}
          {page === 'board' && (
            <div className="w-full max-w-[1180px] mx-auto px-4 sm:px-7 xl:px-9 py-5 sm:py-7 space-y-5 sm:space-y-6">
              <div className="flex flex-wrap items-end justify-between gap-4">
                <div>
                  <div className="flex items-center gap-2 text-[11px] font-medium uppercase tracking-[0.13em] text-[#8b827e] mb-2">
                    <span className="w-2 h-2 rounded-full bg-[#171a1c]" /> Your workspace
                  </div>
                  <h1 className="nv-serif text-[26px] sm:text-[32px] text-[#171a1c]">Good morning, {account?.name?.split(' ')[0] || 'there'}</h1>
                  <p className="text-sm text-[#7c726d] mt-1">Here’s what moved while you were away.</p>
                </div>
                <div className="flex gap-2">
                  <span className="inline-flex items-center gap-2 rounded-full border border-[#e7e4e1] bg-white px-3 py-2 text-xs text-[#4d514f]"><span className={`w-2 h-2 rounded-full ${serviceStatus?.modelConfigured ? 'bg-emerald-500' : 'bg-[#9aa1a4]'}`} />{serviceStatus?.modelConfigured ? `${serviceStatus.provider}/${serviceStatus.model} ready` : `Configure ${serviceStatus?.provider || 'primary'} model`}</span>
                  <button type="button" onClick={() => navigate('new')} disabled={!ticketRepositories.length} title={!ticketRepositories.length ? 'Connect a GitHub repository first' : undefined} className="inline-flex items-center gap-2 rounded-xl bg-[#171a1c] px-4 py-2.5 text-xs font-semibold text-white hover:bg-[#2b3033] border-0 cursor-pointer disabled:cursor-not-allowed disabled:opacity-45"><Plus size={14} />{ticketRepositories.length ? 'New ticket' : 'Connect a repo first'}</button>
                </div>
              </div>

              {githubSetupMessage && <div role="alert" className="flex flex-col gap-3 rounded-2xl border border-[#dfe3e5] bg-[#f7f8f8] p-4 sm:flex-row sm:items-center sm:justify-between"><p className="m-0 text-xs leading-relaxed text-[#42494d]">{githubSetupMessage.message}</p><button type="button" onClick={() => void retryGithubSetup()} className="inline-flex shrink-0 items-center justify-center gap-2 rounded-xl bg-[#171a1c] px-3.5 py-2.5 text-xs font-semibold text-white border-0 cursor-pointer">{githubSetupMessage.action === 'manage' ? 'Manage access' : githubSetupMessage.action === 'refresh' ? 'Refresh repositories' : 'Try again'} <ArrowRight size={13} /></button></div>}

              {githubSetupGuide && !githubSetupGuide.hasRepository && !githubSetupGuide.skipped && <section className="rounded-2xl border border-[#dfe3e5] bg-white p-5 shadow-[0_4px_18px_rgba(30,38,42,.04)] sm:p-6">
                <div className="flex flex-wrap items-start justify-between gap-3"><div><div className="mb-2 inline-flex items-center gap-2 text-[10px] font-semibold uppercase tracking-[.14em] text-[#7c8589]"><span className="h-2 w-2 rounded-full bg-[#171a1c]" /> Quick setup</div><h2 className="m-0 text-xl font-semibold tracking-[-.035em] text-[#171a1c]">Connect GitHub to start a fix</h2><p className="mt-1.5 max-w-2xl text-xs leading-relaxed text-[#687175]">Five short steps. Your setup is saved automatically from your GitHub connection and repository settings.</p></div><button type="button" onClick={() => void skipGithubSetup()} disabled={skippingSetup} className="rounded-xl border border-[#dfe3e5] bg-white px-3.5 py-2.5 text-xs font-medium text-[#515a5e] cursor-pointer disabled:opacity-50">{skippingSetup ? 'Saving…' : 'Skip for now'}</button></div>
                <div className="mt-5 grid gap-2.5 lg:grid-cols-5">
                  {[
                    { n: '01', title: 'Sign in to GitHub', done: githubSetupGuide.hasInstallation, copy: 'Use your account or create one on GitHub.' },
                    { n: '02', title: 'Install the app', done: githubSetupGuide.hasInstallation, copy: 'Choose your account, then “Only select repositories”.' },
                    { n: '03', title: 'Choose a repository', done: githubSetupGuide.hasRepository, copy: githubSetupGuide.hasInstallation ? 'Select allowed repos or paste a repo URL below.' : 'The app lists only repositories you allow.' },
                    { n: '04', title: 'Check commands', done: githubSetupGuide.commandsReady, copy: 'We detect the default branch and prefill build and test commands.' },
                    { n: '05', title: 'Create a ticket', done: githubSetupGuide.firstTicketCreated, copy: 'Describe the small change you want reviewed.' },
                  ].map((step) => <div key={step.n} className="rounded-xl bg-[#f7f8f8] p-3"><div className="flex items-center gap-2"><span className="grid h-6 w-6 place-items-center rounded-lg bg-white text-[9px] font-semibold text-[#4c5559]">{step.done ? <Check size={13} className="text-emerald-600" /> : step.n}</span><span className="text-[11px] font-semibold text-[#252b2e]">{step.title}</span></div><p className="mb-0 mt-2 text-[10px] leading-relaxed text-[#747d81]">{step.copy}</p></div>)}
                </div>
                <div className="mt-4 flex flex-wrap items-center gap-2">
                  {!githubSetupGuide.hasInstallation && <><a href="https://github.com/login" target="_blank" rel="noreferrer" className="inline-flex items-center gap-1.5 rounded-xl border border-[#dfe3e5] bg-white px-3.5 py-2.5 text-xs font-medium text-[#42494d] no-underline"><Github size={14} /> Sign in to GitHub</a><a href="https://github.com/signup" target="_blank" rel="noreferrer" className="text-xs font-medium text-[#596266] underline underline-offset-2">Create a GitHub account</a><button type="button" onClick={() => void connectGithub()} title="Open GitHub to install the app and choose repositories" className="inline-flex items-center gap-2 rounded-xl bg-[#171a1c] px-3.5 py-2.5 text-xs font-semibold text-white border-0 cursor-pointer">Choose repos on GitHub <ArrowRight size={13} /></button></>}
                  {githubSetupGuide.hasInstallation && <><span className="inline-flex items-center gap-1.5 rounded-full bg-[#eef0f1] px-3 py-2 text-[10px] font-medium text-[#42494d]"><Check size={12} /> Connected to {githubSetupGuide.installationAccount}</span><button type="button" onClick={() => void refreshGithubRepos()} disabled={refreshingRepos} className="inline-flex items-center gap-2 rounded-xl border border-[#dfe3e5] bg-white px-3.5 py-2.5 text-xs font-semibold text-[#42494d] cursor-pointer disabled:opacity-50"><RefreshCw size={13} className={refreshingRepos ? 'animate-spin' : ''} />{refreshingRepos ? 'Refreshing…' : 'Refresh repos'}</button><button type="button" onClick={() => void manageGithubAccess()} className="inline-flex items-center gap-1.5 rounded-xl border border-[#dfe3e5] bg-white px-3.5 py-2.5 text-xs font-semibold text-[#42494d] cursor-pointer">Manage access <ExternalLink size={12} /></button></>}
                  {githubSetupGuide.hasRepository && <><button type="button" onClick={() => navigate('profile')} className="rounded-xl border border-[#dfe3e5] bg-white px-3.5 py-2.5 text-xs font-semibold text-[#42494d] cursor-pointer">Review build &amp; test commands</button><button type="button" onClick={() => navigate('new')} className="inline-flex items-center gap-2 rounded-xl bg-[#171a1c] px-3.5 py-2.5 text-xs font-semibold text-white border-0 cursor-pointer"><Plus size={13} /> Create your first ticket</button></>}
                </div>
                {githubSetupGuide.hasInstallation && !githubSetupGuide.hasRepository && <form onSubmit={addRepository} className="mt-4 rounded-xl border border-[#e5e8e9] bg-[#f7f8f8] p-3.5"><label htmlFor="setup-repository-url" className="mb-2 block text-[11px] font-semibold text-[#30383b]">Add a repository URL</label><div className="flex flex-col gap-2 sm:flex-row"><input id="setup-repository-url" type="url" value={repoUrl} onChange={(event) => setRepoUrl(event.target.value)} placeholder="https://github.com/owner/repo" required className="h-10 min-w-0 flex-1 rounded-xl border border-[#dfe3e5] bg-white px-3 text-xs outline-none focus:border-[#171a1c]" /><button type="submit" disabled={addingRepository || !repoUrl.trim()} className="rounded-xl bg-[#171a1c] px-4 py-2.5 text-xs font-semibold text-white border-0 cursor-pointer disabled:opacity-50">{addingRepository ? 'Checking access…' : 'Check and add'}</button></div>{repoAddMessage && <p role="status" className="mb-0 mt-2 text-[11px] leading-relaxed text-[#515a5e]">{repoAddMessage} {repoAccessUrl && <a href={repoAccessUrl} target="_blank" rel="noreferrer" className="font-semibold text-[#171a1c] underline underline-offset-2">Give access on GitHub</a>}</p>}</form>}
                <div className="mt-4 rounded-xl border border-[#e5e8e9] bg-white p-3 text-[10px] leading-relaxed text-[#747d81]"><strong className="text-[#42494d]">Access requested:</strong> read and write repository code and pull requests, only for repositories you select. Fixwell works on a new branch; it never pushes to your default branch or merges. You can remove access any time from <button type="button" onClick={() => void manageGithubAccess()} className="border-0 bg-transparent p-0 font-semibold text-[#171a1c] underline underline-offset-2 cursor-pointer">GitHub App settings</button>.</div>
              </section>}

              {githubSetupGuide && githubSetupGuide.skipped && !githubSetupGuide.hasRepository && <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#e5e8e9] bg-[#f7f8f8] px-4 py-3"><div><div className="text-xs font-semibold text-[#30383b]">GitHub setup is still waiting</div><p className="mb-0 mt-1 text-[10px] text-[#747d81]">Connect one allowed repository to create tickets.</p></div><button type="button" onClick={() => void connectGithub()} className="rounded-xl bg-[#171a1c] px-3.5 py-2.5 text-xs font-semibold text-white border-0 cursor-pointer">Continue setup <ArrowRight size={13} className="ml-1 inline" /></button></div>}

              {githubSetupGuide?.hasRepository && !githubSetupGuide.firstTicketCreated && <section className="rounded-2xl border border-[#dfe3e5] bg-[#f7f8f8] p-4 sm:p-5"><div className="flex flex-wrap items-center justify-between gap-3"><div><div className="text-[10px] font-semibold uppercase tracking-[.13em] text-[#7d878b]">GitHub setup · repository ready</div><h2 className="mb-0 mt-1 text-base font-semibold text-[#202629]">Your repository is connected</h2><p className="mb-0 mt-1 text-xs text-[#687175]">Default branch and starter commands are saved. Review them if this repo uses different scripts.</p></div><button type="button" onClick={() => navigate('new')} className="inline-flex items-center gap-2 rounded-xl bg-[#171a1c] px-3.5 py-2.5 text-xs font-semibold text-white border-0 cursor-pointer"><Plus size={13} /> Create your first ticket</button></div><div className="mt-3 flex flex-wrap gap-2">{githubSetupGuide.repositories.slice(0, 3).map((repository) => <span key={repository.id} className="rounded-lg border border-[#e1e5e6] bg-white px-3 py-2 text-[10px] text-[#596266]"><strong className="text-[#252b2e]">{repository.name}</strong> · {repository.defaultBranch} · {repository.buildCommand} · {repository.testCommand}</span>)}<button type="button" onClick={() => navigate('profile')} className="rounded-lg border border-[#dfe3e5] bg-white px-3 py-2 text-[10px] font-semibold text-[#42494d] cursor-pointer">Edit commands</button></div></section>}

              <div className="grid grid-cols-2 xl:grid-cols-4 gap-3">
                {[
                  { label: 'Tickets handled', value: String(tickets.length), note: 'In this workspace', icon: <LayoutGrid size={16} /> },
                  { label: 'Pull requests', value: String(tickets.filter((t) => t.status === 'PR opened').length), note: 'Ready for review', icon: <GitPullRequest size={16} /> },
                  { label: 'Runs in progress', value: String(tickets.filter((t) => t.status === 'Running').length), note: 'In isolated containers', icon: <Terminal size={16} /> },
                  { label: 'Needs your input', value: String(tickets.filter((t) => t.status === 'Needs input').length), note: 'Waiting on a reply', icon: <MessageCircle size={16} /> },
                ].map((metric) => (
                  <div key={metric.label} className="rounded-2xl border border-[#e6e5e2] bg-white p-4 sm:p-5 shadow-[0_1px_2px_rgba(20,24,28,.03)]">
                    <div className="flex items-center justify-between text-[#777e82]"><span className="text-xs font-medium">{metric.label}</span><span className="grid h-8 w-8 place-items-center rounded-xl bg-[#f1f2f3] text-[#353b3e]">{metric.icon}</span></div>
                    <div className="mt-4 flex items-end gap-2"><span className="text-[30px] leading-none font-semibold tracking-[-0.05em] text-[#171a1c]">{metric.value}</span><span className="pb-0.5 text-[11px] text-[#788087]">{metric.note}</span></div>
                  </div>
                ))}
              </div>

              <div className="grid xl:grid-cols-[1.35fr_1fr] gap-4">
                <section className="rounded-2xl border border-[#e6e5e2] bg-white p-4 sm:p-5">
                  <div className="flex items-center justify-between mb-4"><div><h2 className="text-sm font-semibold text-[#171a1c]">Connected repositories</h2><p className="text-xs text-[#81888b] mt-1">Repositories available to this account</p></div><button type="button" onClick={() => navigate('profile')} className="text-xs font-medium text-[#50595d] bg-transparent border-0 cursor-pointer hover:text-[#171a1c]">Manage <ArrowRight size={12} className="inline ml-1" /></button></div>
                  {repositories.length ? <div className="space-y-2.5">{repositories.slice(0, 5).map((repo) => <div key={repo.id} className="flex min-w-0 items-center gap-3 rounded-xl bg-[#f7f8f8] px-3 py-3"><span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-white text-[#42494d]"><GitBranch size={15} /></span><div className="min-w-0 flex-1"><div className="truncate text-xs font-medium text-[#292f32]">{repo.name}</div><div className="mt-0.5 truncate text-[10px] text-[#81888b]">{repo.defaultBranch} · GitHub App</div></div><span className="h-2 w-2 shrink-0 rounded-full bg-emerald-500" /></div>)}</div> : <div className="rounded-xl bg-[#f7f8f8] p-4 text-xs text-[#687175]">No repositories are connected yet. Add a GitHub App installation in your profile.</div>}
                </section>
                <section className="rounded-2xl border border-[#e6e5e2] bg-white p-4 sm:p-5">
                  <div className="flex items-center justify-between mb-4"><div><h2 className="text-sm font-semibold text-[#171a1c]">Run health</h2><p className="text-xs text-[#81888b] mt-1">Every change stays reviewable</p></div><ShieldCheck size={17} className="text-[#171a1c]" /></div>
                  <div className="space-y-2.5">
                    {[
                      { icon: <GitBranch size={15} />, title: 'Isolated workspaces', detail: 'Fresh container for each ticket', ok: true },
                      { icon: <CheckCircle2 size={15} />, title: 'Build and test gates', detail: 'No PR when checks fail', ok: true },
                      { icon: <GitPullRequest size={15} />, title: 'Human review required', detail: 'Never pushes to main', ok: true },
                    ].map((item) => <div key={item.title} className="flex items-center gap-3 rounded-xl bg-[#f7f8f8] px-3 py-3"><span className="grid h-8 w-8 place-items-center rounded-lg bg-white text-[#4c5559]">{item.icon}</span><div className="min-w-0 flex-1"><div className="text-xs font-medium text-[#292f32]">{item.title}</div><div className="text-[11px] text-[#81888b] mt-0.5">{item.detail}</div></div><span className="h-5 w-5 rounded-full bg-[#e3f2e9] text-[#26814c] grid place-items-center"><Check size={12} /></span></div>)}
                  </div>
                </section>
              </div>

              <section className="rounded-2xl border border-[#e6e5e2] bg-white overflow-hidden">
                <div className="flex flex-wrap items-center justify-between gap-3 px-4 sm:px-5 py-4 border-b border-[#eceeed]">
                  <div><h2 className="text-sm font-semibold text-[#171a1c]">Tickets</h2><p className="text-xs text-[#81888b] mt-1">Track every fix from request to review</p></div>
                  <div className="flex flex-wrap gap-1.5">
                    {(['All', 'Queued', 'Running', 'Needs input', 'PR opened', 'Failed'] as const).map((st) => {
                      const count = st === 'All' ? tickets.length : tickets.filter((t) => t.status === st).length
                      const active = statusFilter === st
                      return <button key={st} type="button" aria-pressed={active} onClick={() => setBoardFilter(st)} className={`px-2.5 py-1.5 rounded-lg text-[10px] sm:text-[11px] font-medium border transition-colors cursor-pointer ${active ? 'bg-[#171a1c] text-white border-[#171a1c]' : 'bg-white text-[#666f73] border-[#e6e8e8] hover:bg-[#f5f6f6]'}`}>{st}<span className="ml-1.5 opacity-65">{count}</span></button>
                    })}
                  </div>
                </div>
                <div className="hidden lg:grid grid-cols-[minmax(160px,1fr)_140px_80px_100px] gap-3 px-5 py-2.5 bg-[#f8f9f9] text-[10px] font-semibold uppercase tracking-[.09em] text-[#8a9295]"><span>Ticket</span><span>Repository</span><span>Updated</span><span>Status</span></div>
                {filteredTickets.length === 0 ? <div className="p-8 text-center text-xs text-[#687175]">No tickets match your filter.</div> : filteredTickets.map((t) => <button key={t.id} type="button" onClick={() => openDetail(t)} className="w-full text-left grid grid-cols-1 lg:grid-cols-[minmax(160px,1fr)_140px_80px_100px] items-center gap-1 lg:gap-3 px-4 sm:px-5 py-3.5 border-t border-[#eff0ef] bg-white hover:bg-[#fafbfb] transition-colors cursor-pointer">
                  <div className="min-w-0"><div className="truncate text-xs font-semibold text-[#242a2d]">{t.title}<span className="ml-2 text-[10px] font-normal text-[#92999c]">{t.id}</span></div><div className="lg:hidden mt-1 text-[10px] text-[#81888b]">{t.repo} · {t.time}</div></div>
                  <div className="hidden lg:block truncate text-[11px] text-[#687175]">{t.repo}</div><div className="hidden lg:block text-[11px] text-[#81888b]">{t.time}</div>
                  <span className={`mt-1 md:mt-0 inline-flex w-fit items-center gap-1.5 px-2 py-1 rounded-lg text-[10px] font-semibold ${STATUS_BADGE[t.status]}`}><span className="w-1.5 h-1.5 rounded-full bg-current opacity-70" />{t.status}</span>
                </button>)}
              </section>

              <section className="rounded-2xl border border-[#e6e5e2] bg-white p-4 sm:p-5">
                {(() => { const recentRuns = tickets.filter((ticket) => ticket.runId).slice(0, 3); return <><div className="flex items-center justify-between mb-4"><div><h2 className="text-sm font-semibold text-[#171a1c]">Recent runs</h2><p className="text-xs text-[#81888b] mt-1">Live status from your agent queue</p></div>{recentRuns[0] && <button type="button" onClick={() => openDetail(recentRuns[0])} className="text-xs font-medium text-[#50595d] bg-transparent border-0 cursor-pointer hover:text-[#171a1c]">Latest run <ArrowRight size={12} className="inline ml-1" /></button>}</div>
                {recentRuns.length ? <div className="space-y-3">{recentRuns.map((ticket) => <button key={ticket.id} type="button" onClick={() => openDetail(ticket)} className="w-full flex items-center gap-3 text-left rounded-xl hover:bg-[#f7f8f8] px-2 py-2 transition-colors border-0 bg-transparent cursor-pointer"><span className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-[#252a2d] text-white text-[10px] font-semibold">{ticket.id.slice(-2)}</span><span className="min-w-0 flex-1"><span className="block truncate text-xs font-medium text-[#2b3134]">{ticket.title}</span><span className="block truncate text-[10px] text-[#858d90] mt-0.5">{ticket.repo} · {ticket.cost} · {ticket.tokens} tokens</span></span><span className={`shrink-0 text-[10px] font-medium ${ticket.status === 'Failed' ? 'text-rose-600' : ticket.status === 'Needs input' ? 'text-[#42494d]' : 'text-[#6d777a]'}`}>{ticket.status}</span></button>)}</div> : <div className="rounded-xl bg-[#f7f8f8] p-4 text-xs text-[#687175]">No agent runs yet. Create a ticket to start the first run.</div>}</> })()}
              </section>
            </div>
          )}
          {/* Ticket Detail (Conversational + Table Layout) */}
          {page === 'detail' && (
            <div className="flex-1 flex flex-col justify-between max-w-3xl w-full min-w-0 mx-auto px-4 sm:px-8 py-5 sm:py-6">
              <div className="space-y-5">
                <div className="flex items-center justify-between gap-3">
                  <button
                    type="button"
                    onClick={() => navigate('board')}
                    className="inline-flex items-center gap-1.5 text-xs text-[#687175] hover:text-[#171a1c] bg-transparent border-0 p-0 cursor-pointer"
                  >
                    <ArrowLeft size={14} />
                    Ticket board
                  </button>
                  <div className="flex items-center gap-2">
                  {(selected.status === 'Queued' || selected.status === 'Failed') && <button type="button" onClick={() => void handleRunTicket()} disabled={runningTicket || !apiConnected} className="inline-flex h-8 items-center gap-2 rounded-lg bg-[#171a1c] px-3 text-[11px] font-semibold text-white border-0 cursor-pointer disabled:opacity-50"><Sparkles size={13} />{runningTicket ? 'Starting…' : selected.status === 'Failed' ? 'Retry run' : 'Run agent'}</button>}
                  <span
                    className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-[11px] font-medium ${STATUS_BADGE[selected.status]}`}
                  >
                    {selected.status}
                  </span>
                  </div>
                </div>

                {/* User Request Bubble (top-right, matching screenshot) */}
                <div className="flex justify-end">
                  <div className="max-w-lg rounded-2xl bg-[#171a1c] px-4 py-3 text-xs sm:text-sm text-white shadow-[0_6px_18px_rgba(23,26,28,.14)]">
                    <div className="font-medium mb-0.5">{selected.title}</div>
                    <div className="text-[#d4d8da] text-xs">{selected.description}</div>
                  </div>
                </div>

                {/* Agent Status Line */}
                <div className="flex items-start gap-2 text-xs text-[#687175]">
                  <span className="w-5 h-5 rounded-full bg-[#171a1c] text-white grid place-items-center">
                    <Sparkles size={11} />
                  </span>
                  <span className="min-w-0 break-words">
                    <strong className="text-[#171a1c] font-medium">Fixwell</strong>{' '}
                    {selected.steps.length > 0
                      ? `ran ${selected.steps.length} steps for ${selected.repo} · ${selected.tokens} tokens (${selected.cost})`
                      : `queued for ${selected.repo}`}
                  </span>
                </div>

                {/* Step Log Table */}
                <div className="rounded-2xl border border-[#cfd5d8] bg-white overflow-hidden shadow-[0_3px_12px_rgba(23,26,28,.05)]">
                  <div className="grid grid-cols-[110px_1fr_65px] gap-3 px-4 py-2.5 bg-[#eceeef] border-b border-[#d5dade] text-[11px] font-semibold text-[#4b5357]">
                    <span>Tool</span>
                    <span>Action</span>
                    <span className="text-right">Time</span>
                  </div>
                  {selected.steps.length === 0 ? (
                    <div className="p-5 text-xs text-[#687175]">
                      Waiting for container runner…
                    </div>
                  ) : (
                    selected.steps.map((step, idx) => (
                      <div
                        key={idx}
                        className="grid grid-cols-[110px_1fr_65px] items-center gap-3 px-4 py-2.5 border-b border-[#e3e6e8] last:border-b-0 bg-white text-xs"
                      >
                        <span className="inline-flex items-center gap-1.5 font-mono text-[11px] text-[#42494d]">
                          {step.status === 'failed' ? (
                            <X size={12} className="text-rose-600" />
                          ) : step.status === 'running' ? (
                            <Circle size={10} className="text-[#697276] animate-pulse" />
                          ) : (
                            <Check size={12} className="text-emerald-600" />
                          )}
                          {step.label}
                        </span>
                        <span className="text-[#171a1c] truncate">{step.detail}</span>
                        <span className="text-right text-[#8b9295]">{step.duration}</span>
                      </div>
                    ))
                  )}
                </div>

                {conversationMessages.length > 0 && <section aria-label="Clarification history" className="rounded-2xl border border-[#dfe3e5] bg-white p-4 sm:p-5 shadow-[0_3px_12px_rgba(23,26,28,.04)]">
                  <div className="mb-4 flex items-center justify-between gap-3"><h2 className="m-0 text-xs font-semibold text-[#252b2e]">Clarification history</h2><span className="text-[10px] text-[#8b9295]">{conversationMessages.length} message{conversationMessages.length === 1 ? '' : 's'}</span></div>
                  <div className="space-y-3">
                    {conversationMessages.map((message, index) => <div key={`${message.role}-${index}`} className={`flex ${message.role === 'user' ? 'justify-end' : 'justify-start'}`}>
                      <div className={`max-w-[92%] rounded-2xl px-3.5 py-3 ${message.role === 'user' ? 'bg-[#171a1c] text-white' : 'bg-[#f1f2f3] text-[#252b2e]'}`}>
                        <div className={`mb-1 text-[9px] font-semibold uppercase tracking-[.1em] ${message.role === 'user' ? 'text-[#cbd0d2]' : 'text-[#737c80]'}`}>{message.role === 'user' ? 'You' : 'Agent asked'}</div>
                        <p className="m-0 whitespace-pre-wrap break-words text-xs leading-relaxed">{message.content}</p>
                        {message.createdAt && <div className={`mt-1.5 text-[9px] ${message.role === 'user' ? 'text-[#aeb5b7]' : 'text-[#8b9295]'}`}>{new Date(message.createdAt).toLocaleString()}</div>}
                      </div>
                    </div>)}
                  </div>
                </section>}

                {selected.status === 'Failed' && (() => {
                  const failure = explainFailure(selected)
                  const technical = safeTechnicalDetails([selected.error, [...selected.steps].reverse().find((step) => step.status === 'failed')?.detail].filter(Boolean).join('\n\n') || 'No error details were recorded.')
                  return <section aria-labelledby="run-failure-title" className="overflow-hidden rounded-2xl border border-[#d7dcde] bg-white shadow-[0_5px_18px_rgba(23,26,28,.05)]">
                    <div className="border-b border-[#e3e6e8] bg-[#f1f2f3] px-4 py-3.5 sm:px-5">
                      <h2 id="run-failure-title" className="m-0 text-sm font-semibold text-[#171a1c]">Run failed</h2>
                      <p className="mt-1.5 text-xs leading-relaxed text-[#343b3f]">{failure.happened}</p>
                    </div>
                    <div className="space-y-3 p-4 sm:p-5">
                      <p className="m-0 text-xs leading-relaxed text-[#687175]"><strong className="font-semibold text-[#30373a]">Likely reason: </strong>{failure.reason}</p>
                      <p className="m-0 text-xs leading-relaxed text-[#687175]"><strong className="font-semibold text-[#30373a]">What to do: </strong>{failure.next}</p>
                      <div className="flex flex-wrap items-center gap-3 pt-1">
                        <button type="button" onClick={() => void handleRunTicket()} disabled={runningTicket || !apiConnected} className="inline-flex h-9 items-center gap-2 rounded-xl bg-[#171a1c] px-4 text-xs font-semibold text-white border-0 cursor-pointer hover:bg-[#303438] disabled:opacity-50"><RefreshCw size={13} className={runningTicket ? 'animate-spin' : ''} />{runningTicket ? 'Starting…' : 'Retry'}</button>
                        <details className="min-w-0 flex-1 text-xs text-[#687175]">
                          <summary className="w-fit cursor-pointer select-none rounded-lg px-2 py-2 font-medium hover:bg-[#f4f5f5]">Technical details</summary>
                          <pre className="mt-2 max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-xl border border-[#e3e6e8] bg-[#f7f8f8] p-3 font-mono text-[10px] leading-relaxed text-[#42494d]">{technical}</pre>
                        </details>
                      </div>
                    </div>
                  </section>
                })()}

                {/* Needs-input review card */}
                {selected.status === 'Needs input' && selected.asker && (
                  <section className="overflow-hidden rounded-2xl border border-[#d7dcde] bg-[#ffffff] shadow-[0_5px_18px_rgba(48,40,36,.04)]">
                    <div className="flex flex-col items-start gap-3 bg-[#171a1c] px-4 sm:flex-row sm:items-center sm:justify-between sm:px-5 py-3.5 border-b border-[#dfe3e5]"><div className="flex min-w-0 items-center gap-3"><span className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-[#ffffff] border border-[#dfe3e5] text-[#171a1c]"><MessageCircle size={16} /></span><div className="min-w-0"><div className="text-xs font-semibold text-white">A quick clarification</div><div className="text-[10px] text-[#cbd0d2] mt-0.5">The agent paused before making an assumption</div></div></div><span className="rounded-full bg-[#ffffff] px-2.5 py-1 text-[10px] font-semibold text-[#42494d] border border-[#dfe3e5]">Waiting for you</span></div>
                    <div className="p-4 sm:p-5"><div className="text-[10px] font-semibold uppercase tracking-[.1em] text-[#8b9295] mb-1.5">Agent question</div><p className="text-sm leading-relaxed font-medium text-[#252b2e]">{selected.asker}</p>
                      <form onSubmit={handleReplySubmit} className="mt-4"><label className="block text-[11px] font-semibold text-[#42494d] mb-2">Your clarification</label><div className="flex flex-col sm:flex-row gap-2"><input value={reply} onChange={(e) => setReply(e.target.value)} placeholder="Enter your answer…" className="h-11 w-full sm:min-w-0 sm:flex-1 rounded-xl border border-[#dfe3e5] bg-[#f7f8f8] px-3.5 text-xs text-[#252b2e] placeholder:text-[#988a83] focus:outline-none focus:border-[#171a1c] focus:bg-white" /><button type="submit" disabled={!reply.trim()} className="inline-flex h-11 items-center justify-center gap-2 rounded-xl bg-[#171a1c] px-4 text-xs font-semibold text-white border-0 cursor-pointer hover:bg-[#303438] disabled:bg-[#171a1c] disabled:opacity-100 disabled:cursor-not-allowed"><Send size={13} /> Send answer</button></div><p className="mt-2 text-[10px] text-[#8b9295]">Your question and answer stay in this ticket’s history.</p></form>
                    </div>
                  </section>
                )}
                {/* Action Pills */}
                <div className="flex flex-wrap items-center gap-2.5">
                  {selected.status === 'PR opened' && selected.prUrl && (
                    <a
                      href={selected.prUrl}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex max-w-full flex-wrap items-center gap-1.5 min-h-9 px-3 sm:px-4 py-2 rounded-full bg-[#171a1c] hover:bg-[#303438] text-white text-left text-xs font-medium no-underline transition-colors"
                    >
                      <GitPullRequest size={13} />
                      View pull request · {selected.repo}
                      <ArrowUpRight size={13} />
                    </a>
                  )}
                  <span className="inline-flex max-w-full min-w-0 items-center gap-1.5 h-9 px-3 sm:px-4 rounded-full bg-white text-[#687175] text-xs border border-[#e5e8e9]">
                    <GitBranch size={13} />
                    <span className="truncate">{selected.branch}</span>
                  </span>
                </div>
              </div>

              {selected.status !== 'Needs input' && (
              <form
                onSubmit={handleReplySubmit}
                className="mt-6 pt-3 sticky bottom-0 bg-white pb-2"
              >
                <div className="flex items-center gap-2 h-11 pl-4 pr-1.5 rounded-full border border-[#e5e8e9] bg-white shadow-xs focus-within:border-[#171a1c]">
                  <Paperclip size={15} className="text-[#8b9295] shrink-0" />
                  <input
                    value={reply}
                    onChange={(e) => setReply(e.target.value)}
                    placeholder="Ask a follow-up…"
                    className="flex-1 bg-transparent border-0 text-xs text-[#171a1c] placeholder:text-[#8b9295] focus:outline-none"
                  />
                  <button
                    type="submit"
                    aria-label="Send reply"
                    className="w-8 h-8 rounded-full bg-[#140f0d] hover:bg-[#2a211d] text-white grid place-items-center border-0 cursor-pointer shrink-0 transition-colors"
                  >
                    <Send size={13} />
                  </button>
                </div>
              </form>
              )}
            </div>
          )}

          {/* New Ticket Form */}
          {page === 'new' && (
            <div className="w-full max-w-[1040px] mx-auto px-4 sm:px-8 xl:px-10 py-6 sm:py-10">
              <button type="button" onClick={() => navigate('board')} className="inline-flex items-center gap-2 text-xs font-medium text-[#727c80] hover:text-[#171a1c] bg-transparent border-0 p-0 mb-7 cursor-pointer"><ArrowLeft size={14} /> Back to overview</button>
              <div className="mb-7"><div className="flex items-center gap-2 text-[10px] font-semibold uppercase tracking-[.14em] text-[#8b9295] mb-2"><span className="w-2 h-2 rounded-full bg-[#171a1c]" /> New request</div><h1 className="nv-serif text-[28px] sm:text-[36px] text-[#171a1c]">What should we <span className="nv-serif-italic text-[#171a1c]">fix?</span></h1><p className="mt-2 text-sm text-[#687175]">Give the agent the context it needs. If anything is unclear, it will ask before editing.</p></div>
              <div className="grid lg:grid-cols-[minmax(0,1.45fr)_minmax(250px,.8fr)] gap-5 items-start">
                <form onSubmit={handleCreateTicket} className="rounded-2xl border border-[#cfd6d9] bg-white p-5 sm:p-7 shadow-[0_8px_28px_rgba(23,26,28,.07)]">
                  {!ticketRepositories.length && <div className="mb-5 rounded-xl border border-[#dfe3e5] bg-[#f1f2f3] p-4"><div className="text-xs font-semibold text-[#252b2e]">Connect a GitHub repository first</div><p className="mb-3 mt-1 text-[11px] leading-relaxed text-[#687175]">Tickets can only run against a repository you allowed in the GitHub App.</p><button type="button" onClick={() => navigate('board')} className="rounded-xl bg-[#171a1c] px-3.5 py-2.5 text-xs font-semibold text-white border-0 cursor-pointer">Set up GitHub <ArrowRight size={13} className="ml-1 inline" /></button></div>}
                  {formError && <div className="mb-5 p-3.5 rounded-xl bg-rose-50 border border-rose-200 text-xs text-rose-800">{formError}</div>}
                  <div className="mb-5"><label className="block text-xs font-semibold text-[#252b2e] mb-2">Ticket title <span className="text-[#171a1c]">*</span></label><input value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} placeholder="e.g. Update the footer copyright year" className="w-full h-12 px-4 rounded-xl border border-[#e4e7e8] bg-[#f7f8f8] text-sm text-[#171a1c] placeholder:text-[#9aa1a4] focus:outline-none focus:border-[#171a1c] focus:bg-white transition-colors" /><div className="mt-1.5 text-[10px] text-[#8b9295]">A short, specific summary works best.</div></div>
                  <div className="mb-5"><label className="block text-xs font-semibold text-[#252b2e] mb-2">What needs changing? <span className="text-[#171a1c]">*</span></label><textarea value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} placeholder="Describe the current behavior and the result you expect…" rows={6} className="w-full p-4 rounded-xl border border-[#e4e7e8] bg-[#f7f8f8] text-sm leading-relaxed text-[#171a1c] placeholder:text-[#9aa1a4] focus:outline-none focus:border-[#171a1c] focus:bg-white transition-colors resize-y" /><div className="mt-1.5 flex flex-col gap-1 text-[10px] text-[#8b9295] sm:flex-row sm:justify-between"><span>Include the page or component if you know it.</span><span>{form.description.length} characters</span></div></div>
                <div className="mb-6"><label htmlFor="ticket-repository" className="block text-xs font-semibold text-[#252b2e] mb-2">Repository</label><div className="relative"><GitBranch size={15} className="absolute left-4 top-1/2 -translate-y-1/2 text-[#778185] pointer-events-none" /><select id="ticket-repository" required value={form.repositoryId} onChange={(e) => setForm({ ...form, repositoryId: e.target.value })} className="w-full h-12 pl-11 pr-4 rounded-xl border border-[#e4e7e8] bg-[#f7f8f8] text-sm text-[#252b2e] focus:outline-none focus:border-[#171a1c] focus:bg-white"><option value="" disabled>{ticketRepositories.length ? 'Select a GitHub repository' : 'No GitHub repositories connected'}</option>{ticketRepositories.map((repository) => <option key={repository.id} value={repository.id}>{repository.name}</option>)}</select></div><div className="mt-1.5 text-[10px] text-[#8b9295]">{ticketRepositories.length ? 'Choose one of your allowed GitHub repositories. This selection is fixed once a run starts.' : 'Connect GitHub and allow at least one repository in Profile to create a ticket.'}</div></div>
                  <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 border-t border-[#efe4de] pt-5"><span className="inline-flex items-center gap-2 text-[11px] text-[#687175]"><ShieldCheck size={15} className="text-emerald-600" /> Runs in a fresh, secret-free container</span><button type="submit" disabled={!ticketRepositories.length} className="inline-flex items-center justify-center gap-2 h-11 px-5 rounded-xl bg-[#171a1c] hover:bg-[#303438] text-white text-xs font-semibold border-0 cursor-pointer transition-colors shadow-[0_3px_8px_rgba(23,26,28,.16)] disabled:cursor-not-allowed disabled:opacity-45">Create ticket <ArrowRight size={14} /></button></div>
                </form>
                <aside className="rounded-2xl border border-[#c8d0d3] bg-white p-5 sm:p-6 shadow-[0_8px_24px_rgba(23,26,28,.08)]">
                  <div className="flex items-center gap-2.5 mb-4"><span className="grid h-8 w-8 place-items-center rounded-xl bg-white text-[#171a1c] border border-[#dfe3e5]"><Sparkles size={15} /></span><div><div className="text-xs font-semibold text-[#252b2e]">What happens next</div><div className="text-[10px] text-[#8b9295]">A careful, reviewable run</div></div></div>
                  <div className="space-y-4">{[{ n: '01', title: 'Find and read', desc: 'The agent searches your repo and reads each file before editing.' }, { n: '02', title: 'Make and verify', desc: 'Build and tests run in an isolated container, with up to three fix attempts.' }, { n: '03', title: 'Hand back a PR', desc: 'A pull request opens only after checks pass. You decide what ships.' }].map((step) => <div key={step.n} className="flex gap-3"><span className="grid h-7 w-7 shrink-0 place-items-center rounded-lg bg-[#f1f3f4] border border-[#d6dcde] text-[10px] font-semibold text-[#171a1c]">{step.n}</span><div><div className="text-xs font-semibold text-[#42494d]">{step.title}</div><p className="text-[11px] leading-relaxed text-[#747d81] mt-1">{step.desc}</p></div></div>)}</div>
                  <div className="mt-5 rounded-xl border border-[#d8dfe1] bg-[#f7f8f8] p-3.5"><div className="flex items-center gap-2 text-[10px] font-semibold text-[#42494d]"><ShieldCheck size={13} className="text-emerald-600" /> Protected by default</div><p className="text-[10px] leading-relaxed text-[#687175] mt-1.5">Tests, package files, and GitHub workflows stay untouched. The agent never pushes to main.</p></div>
                </aside>
              </div>
            </div>
          )}
          {page === 'profile' && (
            <div className="w-full max-w-[920px] mx-auto px-4 sm:px-8 py-7 sm:py-10">
              <button type="button" onClick={() => navigate('board')} className="inline-flex items-center gap-2 text-xs font-medium text-[#727c80] hover:text-[#171a1c] bg-transparent border-0 p-0 mb-7 cursor-pointer"><ArrowLeft size={14} /> Back to overview</button>
              <div className="mb-7"><div className="text-[10px] font-semibold uppercase tracking-[.14em] text-[#8b9295] mb-2">Account</div><h1 className="nv-serif text-3xl text-[#171a1c]">Your profile</h1><p className="mt-2 text-sm text-[#687175]">Manage your account and connected repositories.</p></div>
              {profileMessage && <div role="status" className="mb-5 rounded-xl border border-[#dfe3e5] bg-[#f1f2f3] px-4 py-3 text-xs text-[#42494d]">{profileMessage}</div>}
              <div className="grid gap-5 lg:grid-cols-2">
                <section className="rounded-2xl border border-[#dfe3e5] bg-white p-5 sm:p-6">
                  <h2 className="text-sm font-semibold text-[#202629]">Profile details</h2>
                  <form onSubmit={saveProfile} className="mt-4 space-y-4">
                    <label className="block text-xs font-medium text-[#42494d]">Name<input value={profileName} onChange={(event) => setProfileName(event.target.value)} required className="mt-2 h-11 w-full rounded-xl border border-[#dfe3e5] bg-[#f7f8f8] px-3.5 text-sm outline-none focus:border-[#171a1c]" /></label>
                    <label className="block text-xs font-medium text-[#42494d]">Email<input value={account?.email || ''} readOnly className="mt-2 h-11 w-full rounded-xl border border-[#dfe3e5] bg-[#f1f2f3] px-3.5 text-sm text-[#687175]" /></label>
                    <button className="rounded-xl bg-[#171a1c] px-4 py-2.5 text-xs font-semibold text-white border-0 cursor-pointer">Save profile</button>
                  </form>
                </section>
                <section className="rounded-2xl border border-[#dfe3e5] bg-white p-5 sm:p-6">
                  <h2 className="text-sm font-semibold text-[#202629]">Change password</h2>
                  <form onSubmit={changePassword} className="mt-4 space-y-3">
                    <input aria-label="Current password" required type="password" autoComplete="current-password" placeholder="Current password" value={passwordForm.current} onChange={(event) => setPasswordForm({ ...passwordForm, current: event.target.value })} className="h-11 w-full rounded-xl border border-[#dfe3e5] bg-[#f7f8f8] px-3.5 text-sm outline-none focus:border-[#171a1c]" />
                    <input aria-label="New password" required minLength={8} type="password" autoComplete="new-password" placeholder="New password (8+ characters)" value={passwordForm.next} onChange={(event) => setPasswordForm({ ...passwordForm, next: event.target.value })} className="h-11 w-full rounded-xl border border-[#dfe3e5] bg-[#f7f8f8] px-3.5 text-sm outline-none focus:border-[#171a1c]" />
                    <button className="rounded-xl border border-[#dfe3e5] bg-white px-4 py-2.5 text-xs font-semibold text-[#252b2e] cursor-pointer">Update password</button>
                  </form>
                </section>
                <section className="rounded-2xl border border-[#dfe3e5] bg-white p-5 sm:p-6 lg:col-span-2">
                  <div className="flex flex-wrap items-center justify-between gap-4"><div><h2 className="text-sm font-semibold text-[#202629]">Sessions</h2><p className="mt-1 text-xs text-[#687175]">Sign out everywhere, including this device. Other devices will be signed out the next time they make a request.</p></div><button type="button" onClick={() => void logoutAllDevices()} className="inline-flex items-center gap-2 rounded-xl border border-[#dfe3e5] bg-white px-4 py-2.5 text-xs font-semibold text-[#252b2e] cursor-pointer hover:bg-[#f7f8f8]"><LogOut size={14} /> Log out all devices</button></div>
                </section>
                <section className="rounded-2xl border border-[#dfe3e5] bg-white p-5 sm:p-6 lg:col-span-2">
                  <div className="flex flex-wrap items-center justify-between gap-3"><div><h2 className="text-sm font-semibold text-[#202629]">GitHub connection</h2><p className="mt-1 text-xs text-[#687175]">Choose an installation and repositories through the GitHub App.</p></div>{account?.githubConnected ? <div className="flex flex-wrap items-center gap-2"><button type="button" onClick={refreshGithubRepos} disabled={refreshingRepos} className="inline-flex items-center gap-2 rounded-xl border border-[#dfe3e5] bg-white px-3.5 py-2.5 text-xs font-semibold text-[#252b2e] disabled:opacity-60 cursor-pointer"><RefreshCw size={13} className={refreshingRepos ? 'animate-spin' : ''} />{refreshingRepos ? 'Refreshing…' : 'Refresh repos'}</button><button type="button" onClick={manageGithubAccess} className="inline-flex items-center gap-2 rounded-xl border border-[#dfe3e5] bg-white px-3.5 py-2.5 text-xs font-semibold text-[#252b2e] cursor-pointer">Manage access <ExternalLink size={13} /></button><button type="button" onClick={disconnectGithub} className="rounded-xl border border-[#dfe3e5] bg-white px-3.5 py-2.5 text-xs font-semibold text-[#252b2e] cursor-pointer">Disconnect {account.githubAccount ? `· ${account.githubAccount}` : ''}</button></div> : <button type="button" onClick={connectGithub} className="inline-flex items-center gap-2 rounded-xl bg-[#171a1c] px-4 py-2.5 text-xs font-semibold text-white border-0 cursor-pointer"><Github size={14} /> Connect GitHub</button>}</div>
                  {!account?.githubConnected && <p className="mt-4 rounded-xl bg-[#f1f2f3] px-3.5 py-3 text-xs text-[#687175]">Connect an installation to list repositories you allowed.</p>}
                  <p className="mt-5 rounded-xl bg-[#f7f8f8] px-3.5 py-3 text-xs leading-relaxed text-[#687175]">Build and test commands tell the agent how to check each repository before it opens a pull request. The defaults are used automatically; edit them only if this repository uses different commands, then save.</p>
                  <div className="mt-5 space-y-3">{repositories.map((repository) => {
                    const draft = repoDrafts[repository.id] || { branch: repository.defaultBranch, build: repository.buildCommand, test: repository.testCommand }
                    return <div key={repository.id} className="rounded-xl border border-[#e5e8e9] p-4">
                      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                        <div className="min-w-0"><div className="truncate text-xs font-semibold text-[#252b2e]">{repository.name}</div><div className="mt-1 truncate text-[10px] text-[#8b9295]">{repository.githubUrl}</div></div>
                        <button type="button" onClick={() => saveRepository(repository)} className="rounded-lg bg-[#171a1c] px-3 py-2 text-[10px] font-semibold text-white border-0 cursor-pointer">Save settings</button>
                      </div>
                      <div className="grid gap-2 sm:grid-cols-3">
                        <label className="grid gap-1.5 text-[10px] font-medium text-[#687175]">Default branch<input aria-label={`${repository.name} default branch`} value={draft.branch} onChange={(event) => setRepoDrafts({ ...repoDrafts, [repository.id]: { ...draft, branch: event.target.value } })} placeholder="main" className="h-10 min-w-0 rounded-lg border border-[#e5e8e9] bg-[#f7f8f8] px-3 text-[11px] text-[#252b2e]" /></label>
                        <label className="grid gap-1.5 text-[10px] font-medium text-[#687175]">Build command<input aria-label={`${repository.name} build command`} value={draft.build} onChange={(event) => setRepoDrafts({ ...repoDrafts, [repository.id]: { ...draft, build: event.target.value } })} placeholder="npm run build" className="h-10 min-w-0 rounded-lg border border-[#e5e8e9] bg-[#f7f8f8] px-3 text-[11px] text-[#252b2e]" /></label>
                        <label className="grid gap-1.5 text-[10px] font-medium text-[#687175]">Test command<input aria-label={`${repository.name} test command`} value={draft.test} onChange={(event) => setRepoDrafts({ ...repoDrafts, [repository.id]: { ...draft, test: event.target.value } })} placeholder="npm test" className="h-10 min-w-0 rounded-lg border border-[#e5e8e9] bg-[#f7f8f8] px-3 text-[11px] text-[#252b2e]" /></label>
                      </div>
                    </div>
                  })}{repositories.length === 0 && <p className="rounded-xl bg-[#f1f2f3] p-4 text-xs text-[#687175]">No GitHub repositories are connected yet.</p>}</div>
                </section>
              </div>
              <div className="mt-5 flex justify-end"><button type="button" onClick={handleLogout} className="inline-flex items-center gap-2 rounded-xl border border-[#dfe3e5] bg-white px-4 py-2.5 text-xs font-semibold text-[#42494d] cursor-pointer"><LogOut size={14} /> Sign out</button></div>
            </div>
          )}
          {/* How your agent works */}
          {page === 'settings' && (
            <div className="w-full max-w-[860px] mx-auto px-4 sm:px-8 py-7 sm:py-10">
              <button type="button" onClick={() => navigate('board')} className="mb-6 inline-flex items-center gap-2 border-0 bg-transparent p-0 text-xs font-medium text-[#727c80] hover:text-[#171a1c] cursor-pointer"><ArrowLeft size={14} /> Back to overview</button>
              <div className="mb-7"><div className="mb-2 text-[10px] font-semibold uppercase tracking-[.14em] text-[#8b9295]">A careful process</div><h1 className="nv-serif text-3xl text-[#171a1c]">How your agent <span className="nv-serif-italic">works.</span></h1><p className="mt-2 text-sm text-[#687175]">A few clear steps keep each website fix safe and reviewable.</p></div>
              {rulesMessage && <div role="status" className="mb-5 rounded-xl border border-[#dfe3e5] bg-[#f1f2f3] px-4 py-3 text-xs text-[#42494d]">{rulesMessage}</div>}
              <div className="mb-5 grid gap-3 sm:grid-cols-2">
                {[
                  ['Reads before changing', 'It looks through your website files first so it understands what is there.'],
                  ['Tests every fix', 'It checks the build and tests before asking you to review the change.'],
                  ['Asks when unsure', 'If your request could mean more than one thing, it asks you first.'],
                  ['You approve every change', 'It opens a pull request for you. You decide what happens next.'],
                ].map(([title, description]) => <section key={title} className="rounded-2xl border border-[#dfe3e5] bg-white p-5"><span className="grid h-8 w-8 place-items-center rounded-xl bg-[#f1f2f3] text-[#30383b]"><CheckCircle2 size={16} /></span><h2 className="mt-4 text-sm font-semibold text-[#202629]">{title}</h2><p className="mt-1.5 text-xs leading-relaxed text-[#687175]">{description}</p></section>)}
              </div>
              <form onSubmit={saveAgentRules} className="rounded-2xl border border-[#dfe3e5] bg-white p-5 sm:p-6 shadow-[0_4px_18px_rgba(30,38,42,.04)]">
                <h2 className="text-sm font-semibold text-[#202629]">Retry attempts if a check fails</h2>
                <p className="mt-1 text-xs leading-relaxed text-[#687175]">Choose how many times the agent may try again after a build or test failure.</p>
                <label className="mt-4 block text-xs font-semibold text-[#42494d]">Number of attempts <span className="font-normal text-[#8b9295]">(1–3)</span><select aria-label="Retry attempts if a check fails" value={agentRules.maxFixAttempts} onChange={(event) => setAgentRules({ ...agentRules, maxFixAttempts: Number(event.target.value) })} className="mt-2 h-11 w-full max-w-xs rounded-xl border border-[#dfe3e5] bg-[#f7f8f8] px-3.5 text-sm text-[#252b2e] outline-none focus:border-[#171a1c]"><option value={1}>1 attempt</option><option value={2}>2 attempts</option><option value={3}>3 attempts</option></select></label>
                <button type="submit" disabled={savingRules} className="mt-5 inline-flex h-10 items-center justify-center gap-2 rounded-xl bg-[#171a1c] px-4 text-xs font-semibold text-white border-0 cursor-pointer hover:bg-[#303438] disabled:opacity-60">{savingRules ? 'Saving…' : 'Save'} <ArrowRight size={13} /></button>
              </form>
              <section className="mt-5 rounded-2xl border border-[#dfe3e5] bg-[#f7f8f8] p-5 sm:p-6">
                <h2 className="text-sm font-semibold text-[#202629]">What it will never do</h2>
                <ul className="mt-3 grid gap-2 text-xs text-[#566064] sm:grid-cols-2"><li className="rounded-xl border border-[#e5e8e9] bg-white px-3 py-3">Merge a pull request</li><li className="rounded-xl border border-[#e5e8e9] bg-white px-3 py-3">Change your main branch</li><li className="rounded-xl border border-[#e5e8e9] bg-white px-3 py-3">Edit tests</li><li className="rounded-xl border border-[#e5e8e9] bg-white px-3 py-3">Edit project settings files</li></ul>
              </section>
            </div>
          )}
          {account && <div className="xl:hidden border-t border-[#e5e8e9] bg-[#fbfcfc] p-4 sm:p-5"><div className="mx-auto max-w-[1180px]"><UsagePerformance usage={usage} error={usageError} /></div></div>}
        </main>

        {account && <aside className="hidden min-h-0 overflow-y-auto overscroll-contain [scrollbar-width:thin] xl:block xl:w-[300px] 2xl:w-[330px] bg-[#fbfcfc] border-l border-[#e5e8e9] p-4">
          <UsagePerformance usage={usage} error={usageError} />
        </aside>}
      </div>
    </div>
  )
}

export default App
