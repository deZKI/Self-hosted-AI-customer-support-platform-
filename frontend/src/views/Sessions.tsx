'use client'

import { useState, useEffect, useRef, useCallback } from 'react'
import { useTranslation } from 'react-i18next'
import { useParams, useSearchParams } from 'react-router-dom'
import { useAuth } from '../context/AuthContext'
import AdminLayout from '../components/AdminLayout'
import HelpTooltip from '../components/HelpTooltip'
import { Icon } from '../components/Icon'
import { MarkdownRenderer } from '../components/MarkdownRenderer'
import { useIsMobile } from '../hooks/useMediaQuery'
import { WS_BASE_URL } from '../lib/env'
import { api, substituteMacroVariables } from '../services/api'
import type { Macro } from '../services/api'
import { formatDateTime } from '../lib/formatDate'
import { formatAssistantMessageContent } from '../utils/citations'

interface Session {
  id: string
  session_id: string
  visitor_id?: string
  visitor_country?: string
  visitor_city?: string
  /**
   * #73/#72: личность из prechat/offline-формы на сессии.
   * Nullable-колонки `chat_sessions`, заполняются lead upsert — шапка
   * транскрипта может показать имя, а не только visitor id. В LIST
   * (`SessionListItem`) полей ещё нет: пока пусто — ничего не рисуем,
   * значения не выдумываем.
   */
  contact_name?: string | null
  contact_email?: string | null
  status: string
  /** #43: кто отвечает дальше. `taken_over` ⇒ `human`. */
  mode?: 'ai' | 'human'
  human_replied_at?: string | null
  message_count: number
  created_at: string
  updated_at?: string
  last_message?: string
}

/** #43: все статусы бэкенда, включая legacy `closed`. */
type SessionStatus = 'active' | 'taken_over' | 'resolved' | 'closed' | 'paused'

/** Четыре явных действия плюс reopen (#43). */
type SessionAction = 'reply' | 'takeover' | 'release' | 'resolve' | 'reopen'

interface Message {
  id: number
  role: string
  content: string
  sources?: Array<{
    type: 'url' | 'file'
    title?: string
    url?: string
    snippet?: string
    question?: string
    id?: string
  }>
  /** #42: сигнал retrieval 0..1; null — ничего не достали. */
  confidence?: number | null
  /** #42: true, если ответ по сути не ответил (см. answer_quality.py). */
  is_unanswered?: boolean
  /**
   * #60: как получен ответ. `scripted` — keyword-match FAQ, без вызова модели.
   */
  mode?: 'ai' | 'human' | 'scripted'
  /** #60: что сматчило `scripted` — сейчас всегда `keyword`. */
  matched_by?: string | null
  created_at: string
}

/** Ниже порога ответ достаточно слабый для badge в транскрипте (#42). */
const LOW_CONFIDENCE_THRESHOLD = 0.5

/** 3b: размер страницы списка. Не больше backend `limit`. */
const SESSIONS_PAGE_SIZE = 50

/** Чип confidence: процент в mono или em dash. */
function confidenceLabel(confidence: number | null | undefined): string {
  if (typeof confidence !== 'number') return '—'
  return `${Math.round(confidence * 100)}%`
}

export default function Sessions() {
  const { t, i18n } = useTranslation('common')
  const { agentId } = useParams<{ agentId?: string }>()
  const [searchParams] = useSearchParams()
  const { token, admin } = useAuth()
  const isMobile = useIsMobile()
  const [sessions, setSessions] = useState<Session[]>([])
  const [selectedSession, setSelectedSession] = useState<Session | null>(null)
  const [messages, setMessages] = useState<Message[]>([])
  const [filter, setFilter] = useState<
    'all' | 'active' | 'taken_over' | 'resolved' | 'closed'
  >('all')
  const [keyword, setKeyword] = useState('')
  const [inputValue, setInputValue] = useState('')
  const [loading, setLoading] = useState(false)
  // 3b: список постраничный, не «первые 50». `total` с бэка — сколько ещё;
  // `loadingMore` не даёт append стереть уже загруженные строки.
  const [total, setTotal] = useState(0)
  const [loadingMore, setLoadingMore] = useState(false)
  const sessionsRef = useRef<Session[]>([])
  const [sendingMessage, setSendingMessage] = useState(false)
  // #43: Reply-composer — отдельное явное действие, не путать с Take over.
  const [replyOpen, setReplyOpen] = useState(false)
  const [replyDraft, setReplyDraft] = useState('')
  // #74: picker макросов в composer. Источник — `GET /api/v1/admin/macros`
  // (workspace); поиск клиентский; подстановка при INSERT — дальше в поле
  // обычный редактируемый текст, не chip.
  const replyTextareaRef = useRef<HTMLTextAreaElement | null>(null)
  const [macros, setMacros] = useState<Macro[]>([])
  const [macroPickOpen, setMacroPickOpen] = useState(false)
  const [macroSearch, setMacroSearch] = useState('')
  const [macrosLoading, setMacrosLoading] = useState(false)
  const [macroError, setMacroError] = useState<string | null>(null)
  const [pendingAction, setPendingAction] = useState<SessionAction | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  // Issue item 4: поправить ответ ассистента → curated pair в KB.
  const [reviseOpen, setReviseOpen] = useState(false)
  const [reviseDraft, setReviseDraft] = useState('')
  const [reviseSaving, setReviseSaving] = useState(false)
  const [reviseError, setReviseError] = useState<string | null>(null)
  const [reviseSaved, setReviseSaved] = useState<string | null>(null)
  // #42: quality-фильтры списка и write-back «В Q&A».
  // `?unanswered=1` — вход с плитки дашборда в тот же фильтр.
  const [unansweredOnly, setUnansweredOnly] = useState(
    searchParams.get('unanswered') === '1',
  )
  const [qaFromMessageSaving, setQaFromMessageSaving] = useState<number | null>(null)
  const [qaFromMessageSaved, setQaFromMessageSaved] = useState<string | null>(null)
  const [qaFromMessageError, setQaFromMessageError] = useState<string | null>(null)
  // #46: one-click удаление посетителя. `deletingVisitor` ещё и guard от
  // двойного DELETE; счётчики идут в строку подтверждения.
  const [deletingVisitor, setDeletingVisitor] = useState(false)
  const [visitorDeletionResult, setVisitorDeletionResult] = useState<string | null>(
    null,
  )
  const [visitorDeletionError, setVisitorDeletionError] = useState<string | null>(null)
  const wsRef = useRef<WebSocket | null>(null)
  const messagesEndRef = useRef<HTMLDivElement>(null)
  const reconnectTimeoutRef = useRef<NodeJS.Timeout | null>(null)
  const reconnectAttemptRef = useRef(0)
  const isMountedRef = useRef(true)
  const selectedSessionRef = useRef<Session | null>(null)

  const scrollToBottom = useCallback(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [])

  const fetchMessages = useCallback(async (sessionId: string) => {
    if (!token) return

    try {
      const response = await fetch(`/api/v1/admin/sessions/${sessionId}/messages`, {
        headers: { Authorization: `Bearer ${token}` },
      })

      if (response.ok) {
        const data = await response.json()
        setMessages(data)
      }
    } catch (error) {
      console.error('Failed to fetch messages:', error)
    }
  }, [token])

  const fetchSessions = useCallback(
    async (options?: { append?: boolean }) => {
      if (!token) return

      const append = options?.append === true
      const skip = append ? sessionsRef.current.length : 0
      // Не-append refresh (WS, фильтр, результат action) не должен молча
      // выбрасывать уже загруженные страницы. Перезагружаем столько строк,
      // сколько на экране, в пределах cap 200 бэкенда.
      // ponytail: >200 строк refresh обрежет до 200 — поднять `limit` или
      // сделать настоящий pager, когда консоли нужно больше.
      const pageSize = append
        ? SESSIONS_PAGE_SIZE
        : Math.min(200, Math.max(SESSIONS_PAGE_SIZE, sessionsRef.current.length))
      if (append) {
        setLoadingMore(true)
      } else {
        setLoading(true)
      }
      try {
        const statusParam = filter === 'all' ? '' : `&status=${filter}`
        const keywordParam = keyword ? `&keyword=${encodeURIComponent(keyword)}` : ''
        // #42: фильтр «Без ответа / Unanswered» сужает список до сессий,
        // где quality-rule пометил хотя бы одно сообщение ассистента.
        const unansweredParam = unansweredOnly ? '&unanswered=true' : ''

        const response = await fetch(
          `/api/v1/admin/sessions?skip=${skip}&limit=${pageSize}${agentId ? `&agent_id=${agentId}` : ''}${statusParam}${keywordParam}${unansweredParam}`,
          {
            headers: { Authorization: `Bearer ${token}` },
          }
        )

        if (response.ok) {
          const data = await response.json()
          const items: Session[] = data.items || []
          setSessions((current) => (append ? [...current, ...items] : items))
          setTotal(typeof data.total === 'number' ? data.total : items.length)
        }
      } catch (error) {
        console.error('Failed to fetch sessions:', error)
      } finally {
        setLoading(false)
        setLoadingMore(false)
      }
    },
    [filter, keyword, token, unansweredOnly, agentId],
  )

  const loadMoreSessions = useCallback(() => {
    if (loadingMore || loading) return
    void fetchSessions({ append: true })
  }, [fetchSessions, loading, loadingMore])

  // Append читает текущую длину — её нельзя класть в deps колбэка
  // (иначе refetch на каждой странице).
  useEffect(() => {
    sessionsRef.current = sessions
  }, [sessions])

  const connectWebSocket = useCallback(() => {
    if (!token) return

    const wsBaseUrl = WS_BASE_URL || `${window.location.protocol === 'https:' ? 'wss:' : 'ws:'}//${window.location.host}`
    const wsUrl = `${wsBaseUrl}/api/v1/ws/admin?token=${token}${agentId ? `&agent_id=${agentId}` : ''}`

    try {
      wsRef.current = new WebSocket(wsUrl)

      wsRef.current.onopen = () => {
        reconnectAttemptRef.current = 0
        console.log('WebSocket connected')
      }

      wsRef.current.onmessage = (event) => {
        try {
          const data = JSON.parse(event.data)

          if (data.type === 'session_update' || data.type === 'new_message') {
            void fetchSessions()
            const currentSession = selectedSessionRef.current
            const matchedSessionId = data.sessionDbId || data.sessionId
            if (currentSession && matchedSessionId === currentSession.id) {
              void fetchMessages(currentSession.id)
            }
          }
        } catch (error) {
          console.error('Error parsing WebSocket message:', error)
        }
      }

      wsRef.current.onerror = () => {
        console.log('WebSocket connection error')
      }

      wsRef.current.onclose = (event) => {
        // После намеренного close (logout, unmount) не переподключаемся.
        if (!isMountedRef.current) return
        // Нормальное (1000) и policy (1001) закрытие — без reconnect.
        if (event.code === 1000 || event.code === 1001) return

        const delay = Math.min(30000, 1000 * (2 ** reconnectAttemptRef.current))
        reconnectAttemptRef.current += 1
        reconnectTimeoutRef.current = setTimeout(connectWebSocket, delay)
      }
    } catch {
      console.log('WebSocket not available')
    }
  }, [fetchMessages, fetchSessions, token])

  useEffect(() => {
    isMountedRef.current = true
    void fetchSessions()

    return () => {
      isMountedRef.current = false
    }
  }, [fetchSessions])

  useEffect(() => {
    if (!token) return

    connectWebSocket()

    return () => {
      if (wsRef.current) {
        wsRef.current.close()
        wsRef.current = null
      }
      if (reconnectTimeoutRef.current) {
        clearTimeout(reconnectTimeoutRef.current)
        reconnectTimeoutRef.current = null
      }
    }
  }, [connectWebSocket, token])

  useEffect(() => {
    if (selectedSession) {
      void fetchMessages(selectedSession.id)
    }
    selectedSessionRef.current = selectedSession
  }, [fetchMessages, selectedSession])

  useEffect(() => {
    scrollToBottom()
  }, [messages, scrollToBottom])

  /**
   * #43: четыре явных действия. Reply не меняет `status`; takeover глушит
   * бота; release возвращает AI; resolve = обработано и намеренно отдельно
   * от inactivity-`closed`.
   */
  const runSessionAction = useCallback(
    async (sessionId: string, action: SessionAction, message?: string) => {
      setPendingAction(action)
      setActionError(null)
      try {
        let response: Response
        if (action === 'reply') {
          response = await fetch(`/api/v1/admin/sessions/${sessionId}/reply`, {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json',
              Authorization: `Bearer ${token}`,
            },
            body: JSON.stringify({ message }),
          })
        } else if (action === 'takeover') {
          response = await fetch(`/api/v1/admin/sessions/${sessionId}/takeover`, {
            method: 'POST',
            headers: { Authorization: `Bearer ${token}` },
          })
        } else {
          response = await fetch(`/api/v1/admin/sessions/${sessionId}/${action}`, {
            method: 'POST',
            headers: { Authorization: `Bearer ${token}` },
          })
        }

        if (!response.ok) {
          setActionError(t(`handoff.errors.${action}`))
          return false
        }

        const body = await response.json()
        // Каждый action-роут возвращает session — строка перерисовывается
        // из ответа, без угадывания нового состояния.
        const updated = body?.session
        if (updated) {
          setSelectedSession((current) =>
            current && current.id === sessionId
              ? {
                  ...current,
                  status: updated.status ?? current.status,
                  mode: updated.mode ?? current.mode,
                  human_replied_at:
                    updated.human_replied_at ?? current.human_replied_at,
                }
              : current,
          )
        }

        await fetchSessions()
        if (action === 'reply') {
          await fetchMessages(sessionId)
          setReplyDraft('')
          setReplyOpen(false)
        }
        if (action === 'resolve' || action === 'reopen') {
          setReplyOpen(false)
        }
        return true
      } catch (err) {
        console.error(`Failed to ${action} session:`, err)
        setActionError(t(`handoff.errors.${action}`))
        return false
      } finally {
        setPendingAction(null)
      }
    },
    [fetchMessages, fetchSessions, t, token],
  )

  const handleTakeover = (sessionId: string) => {
    void runSessionAction(sessionId, 'takeover')
  }

  /**
   * #74: picker макросов грузит список на каждый open, не раз на mount.
   * Макрос с страницы аккаунта виден/пропадает без reload; failed fetch
   * не оставляет stale-список.
   */
  const loadMacros = useCallback(async () => {
    setMacrosLoading(true)
    setMacroError(null)
    try {
      const payload = await api.listMacros()
      setMacros(Array.isArray(payload.items) ? payload.items : [])
    } catch (err) {
      setMacroError(
        err instanceof Error ? err.message : t('macros.errors.loadFailed'),
      )
    } finally {
      setMacrosLoading(false)
    }
  }, [t])

  const toggleMacroPicker = () => {
    setMacroPickOpen((open) => {
      if (!open) void loadMacros()
      return !open
    })
    setMacroSearch('')
  }

  /**
   * #74: вставить тело макроса в draft **в позицию caret**.
   *
   * Переменные подставляются здесь, при insert, из выбранной сессии
   * (`contact_name` / `contact_email` / public `session_id`) и имени
   * залогиненного админа — в composer только plain text, который можно
   * править до отправки. Ничего не уходит, пока оператор сам не отправит.
   */
  const insertMacro = (macro: Macro) => {
    const body = substituteMacroVariables(macro.body, {
      visitorName: selectedSession?.contact_name ?? null,
      visitorEmail: selectedSession?.contact_email ?? null,
      operatorName: admin?.name ?? null,
      sessionId: selectedSession?.session_id ?? null,
    })
    const element = replyTextareaRef.current
    const start = element?.selectionStart ?? replyDraft.length
    const end = element?.selectionEnd ?? replyDraft.length
    setReplyDraft(
      `${replyDraft.slice(0, start)}${body}${replyDraft.slice(end)}`,
    )
    setMacroPickOpen(false)
    setMacroSearch('')
    // После commit React ставим caret сразу за вставкой — можно продолжать печать.
    if (element) {
      const caret = start + body.length
      requestAnimationFrame(() => {
        element.focus()
        element.setSelectionRange(caret, caret)
      })
    }
  }

  const filteredMacros = macroSearch.trim()
    ? macros.filter((macro) => {
        const needle = macroSearch.trim().toLowerCase()
        return (
          macro.name.toLowerCase().includes(needle) ||
          macro.body.toLowerCase().includes(needle)
        )
      })
    : macros

  const handleReply = async () => {
    if (!replyDraft.trim() || !selectedSession) return
    await runSessionAction(selectedSession.id, 'reply', replyDraft)
  }

  /**
   * Composer в транскрипте по-прежнему бьёт в `/admin/sessions/send`
   * (маршрут и shape ответа те же); #43 убрал только forced takeover.
   */
  const handleSend = async () => {
    if (!inputValue.trim() || !selectedSession) return

    setSendingMessage(true)
    try {
      const response = await fetch('/api/v1/admin/sessions/send', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({
          session_id: selectedSession.id,
          content: inputValue,
        }),
      })

      if (!response.ok) {
        console.error('Failed to send message:', response.statusText)
        alert(t('errors.sendFailed'))
        return
      }

      setInputValue('')
      await fetchMessages(selectedSession.id)
      await fetchSessions()
    } catch (error) {
      console.error('Failed to send message:', error)
      alert(t('errors.sendFailed'))
    } finally {
      setSendingMessage(false)
    }
  }

  const formatTime = (dateString: string) =>
    formatDateTime(dateString, i18n?.language)

  /**
   * Revise answer (issue item 4): правка оператора уходит curated pair в
   * привязанную KB агента — *следующий* такой же вопрос отвечает из неё
   * без reindex.
   */
  const openRevise = (content: string) => {
    setReviseDraft(content)
    setReviseError(null)
    setReviseSaved(null)
    setReviseOpen(true)
  }

  const closeRevise = () => {
    setReviseOpen(false)
    setReviseError(null)
  }

  const handleReviseSubmit = async () => {
    if (!selectedSession || reviseSaving) return
    const answer = reviseDraft.trim()
    if (!answer) {
      setReviseError(t('reviseAnswer.answerRequired'))
      return
    }
    setReviseSaving(true)
    setReviseError(null)
    try {
      const result = await api.reviseAnswer(selectedSession.id, answer)
      setReviseOpen(false)
      setReviseSaved(
        result.replaced
          ? t('reviseAnswer.savedReplaced')
          : t('reviseAnswer.saved'),
      )
    } catch (err) {
      setReviseError(
        err instanceof Error ? err.message : t('reviseAnswer.errors.saveFailed'),
      )
    } finally {
      setReviseSaving(false)
    }
  }

  /**
   * «В Q&A» (#42): один клик превращает triage-ответ в curated pair.
   * Зовёт существующий `POST /admin/qa/from-message/{id}` — бэкенд сам
   * берёт вопрос из предыдущего user-сообщения, ввод не нужен. Добавление
   * пары *и есть* решение triage: строку убираем из unanswered-очереди
   * (само сообщение не трогаем).
   */
  const handleAddToQa = async (messageId: number) => {
    if (qaFromMessageSaving !== null) return
    setQaFromMessageSaving(messageId)
    setQaFromMessageError(null)
    setQaFromMessageSaved(null)
    try {
      const result = await api.addQaFromMessage(messageId)
      setQaFromMessageSaved(result.qa_item.question)
      setMessages((current) =>
        current.map((message) =>
          message.id === messageId
            ? { ...message, is_unanswered: false }
            : message,
        ),
      )
    } catch (err) {
      setQaFromMessageError(
        err instanceof Error
          ? err.message
          : t('unanswered.errors.addFailed'),
      )
      return
    } finally {
      setQaFromMessageSaving(null)
    }

    // Dismiss: ошибка косметика — ответ сохранён.
    try {
      await api.dismissUnanswered(messageId)
      void fetchSessions()
    } catch (err) {
      console.error('Failed to dismiss the unanswered row:', err)
    }
  }

  /**
   * #46: удалить данные посетителя одним кликом после подтверждения.
   *
   * Действие на *посетителе*, не на сессии: у клиента может быть несколько
   * сессий, GDPR-запрос затрагивает все они плюс лиды и отзывы.
   * `window.confirm` — нативный шаг подтверждения (без нового модала).
   *
   * Ответ несёт счётчики строк — toast говорит, что именно удалено.
   */
  const handleDeleteVisitor = async (visitorId: string) => {
    if (deletingVisitor || !visitorId) return
    if (!window.confirm(t('visitorDeletion.confirm', { id: visitorId }))) return

    setDeletingVisitor(true)
    setVisitorDeletionResult(null)
    setVisitorDeletionError(null)
    try {
      const result = await api.deleteVisitor(visitorId)
      setVisitorDeletionResult(
        t('visitorDeletion.deleted', {
          sessions: result.deleted.sessions,
          messages: result.deleted.messages,
          leads: result.deleted.leads,
        }),
      )
      // Сброс выбора и refetch списка.
      if (selectedSession?.visitor_id === visitorId) {
        setSelectedSession(null)
        setMessages([])
      }
      await fetchSessions()
    } catch (err) {
      setVisitorDeletionError(
        err instanceof Error
          ? err.message
          : t('visitorDeletion.errors.failed'),
      )
    } finally {
      setDeletingVisitor(false)
    }
  }

  const rowStyle = isMobile
    ? { flexDirection: 'column' as const, alignItems: 'stretch' as const }
    : undefined

  const iconButtonStyle = isMobile
    ? { minWidth: 44, minHeight: 44 }
    : undefined

  /**
   * #43: `resolved` ≠ таймаут `closed` — отдельный вариант badge DS,
   * не цветовой литерал. Неизвестные значения → нейтральный вариант.
   */
  const statusBadgeClass = (status: string): string => {
    switch (status) {
      case 'active':
        return 'badge badge-success'
      case 'taken_over':
        return 'badge badge-warning'
      case 'resolved':
        return 'badge badge-info'
      case 'closed':
        return 'badge badge-neutral'
      case 'paused':
        return 'badge badge-neutral'
      default:
        return 'badge badge-neutral'
    }
  }

  const statusLabel = (status: string): string => {
    const key: Record<string, string> = {
      all: 'status.all',
      active: 'status.active',
      taken_over: 'status.takenOver',
      resolved: 'status.resolved',
      closed: 'status.ended',
      paused: 'status.paused',
    }
    return t(key[status] ?? 'status.unknown')
  }

  return (
    <AdminLayout>
      <div
        className="admin-page"
        data-testid="sessions-page"
        style={{
          display: 'flex',
          flexDirection: 'column',
          // R1: на узкой ширине скроллится документ; колонка 100vh
          // сожмёт панели списка/сообщений в отдельные скроллбары.
          // На десктопе — рабочая область по высоте viewport.
          minHeight: isMobile ? 'auto' : '100vh',
          paddingBottom: 0,
        }}
      >
        <header className="page-header">
          <div style={{ minWidth: 0 }}>
            <h1 className="page-title">
              {t('settings.chatCenter')}
              <HelpTooltip
                title={t('settings.chatCenter')}
                content={[
                  t('settings.chatCenterDesc'),
                  t('settings.activeDesc'),
                  t('settings.takenOverDesc'),
                  t('settings.endedDesc'),
                  t('settings.searchSupport'),
                ]}
                position="bottom"
                size="sm"
              />
            </h1>
            <p className="page-subtitle">{t('settings.chatCenterDesc')}</p>
          </div>
          <div className="page-actions" style={{ flexWrap: 'wrap' }}>
            {(
              ['all', 'active', 'taken_over', 'resolved', 'closed'] as const
            ).map((status) => (
              <button
                key={status}
                type="button"
                className={filter === status ? 'btn btn-primary' : 'btn btn-secondary'}
                aria-pressed={filter === status}
                onClick={() => setFilter(status)}
              >
                {statusLabel(status)}
              </button>
            ))}
            {/* #42: фильтр триажа. Чип, не статус: сочетается с
             * кнопками статуса, а не заменяет их. */}
            <button
              type="button"
              className={unansweredOnly ? 'btn btn-primary' : 'btn btn-secondary'}
              data-testid="sessions-filter-unanswered"
              aria-pressed={unansweredOnly}
              onClick={() => setUnansweredOnly((value) => !value)}
            >
              {t('unanswered.filter')}
            </button>
          </div>
        </header>

        <div
          style={{
            display: 'flex',
            flex: 1,
            minHeight: 0,
            gap: 'var(--space-4)',
            flexDirection: isMobile ? 'column' : 'row',
            alignItems: 'stretch',
            paddingBottom: isMobile ? 0 : 'var(--space-4)',
          }}
        >
          {/* Список сессий */}
          <section
            aria-label={t('settings.chatCenter')}
            style={{
              display: isMobile && selectedSession ? 'none' : 'flex',
              flexDirection: 'column',
              gap: 'var(--space-3)',
              width: isMobile ? '100%' : '360px',
              flexShrink: 0,
              minWidth: 0,
              minHeight: 0,
            }}
          >
            <div className="field" style={{ marginBottom: 0 }}>
              <label className="field-label" htmlFor="sessions-search">
                {t('buttons.search')}
              </label>
              <input
                id="sessions-search"
                className="input"
                type="search"
                placeholder={t('placeholders.searchPlaceholder')}
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
              />
            </div>

            <div
              style={{
                flex: 1,
                minHeight: 0,
                overflow: 'auto',
                display: 'flex',
                flexDirection: 'column',
              }}
            >
              {loading ? (
                <div className="list" aria-busy="true" data-testid="sessions-loading">
                  {[0, 1, 2, 3].map((index) => (
                    <div key={index} className="list-row">
                      <div className="skeleton skeleton-text" style={{ width: '100%' }} />
                    </div>
                  ))}
                </div>
              ) : sessions.length === 0 ? (
                <div className="empty" data-testid="sessions-empty">
                  <p className="empty-title">{t('labels.noData')}</p>
                </div>
              ) : (
                <ul className="list" data-testid="sessions-list">
                  {sessions.map((session) => {
                    const isSelected = selectedSession?.id === session.id
                    return (
                      <li
                        key={session.id}
                        className={isSelected ? 'list-row is-selected' : 'list-row'}
                        style={rowStyle}
                        data-testid={`session-row-${session.id}`}
                      >
                        <button
                          type="button"
                          className="list-row-main"
                          aria-pressed={isSelected}
                          style={{
                            background: 'transparent',
                            border: 'none',
                            padding: 0,
                            textAlign: 'left',
                            cursor: 'pointer',
                            gap: 'var(--space-1)',
                          }}
                          onClick={() => setSelectedSession(session)}
                        >
                          <span className="list-row-title">
                            {t('settings.sessionWithId', { id: session.session_id })}
                          </span>
                          <span className="list-row-description">
                            {session.visitor_id
                              ? `${t('roles.visitor')}: ${session.visitor_id.slice(0, 12)}...`
                              : `${t('roles.visitor')}: -`}
                          </span>
                          {session.last_message && (
                            <span className="list-row-description">
                              {session.last_message}
                            </span>
                          )}
                          <span
                            className="list-row-meta"
                            style={{
                              flexWrap: 'wrap',
                              justifyContent: 'flex-start',
                              gap: 'var(--space-2)',
                            }}
                          >
                            <span className={statusBadgeClass(session.status)}>
                              {statusLabel(session.status)}
                            </span>
                            <span>{formatTime(session.updated_at || session.created_at)}</span>
                          </span>
                        </button>
                      </li>
                    )
                  })}
                </ul>
              )}
              {/* 3b: иначе консоль не покажет сессию 51+. Счётчик из `total`:
               * контроль исчезает, когда все сессии на экране — и под фильтром. */}
              {sessions.length < total && (
                <button
                  type="button"
                  className="btn btn-secondary"
                  data-testid="sessions-load-more"
                  disabled={loadingMore}
                  onClick={loadMoreSessions}
                  style={{ marginTop: 'var(--space-2)' }}
                >
                  {loadingMore
                    ? t('status.loading')
                    : t('sessions.loadMore', {
                        shown: sessions.length,
                        total,
                        // В Lane C нет своего каталога; текст здесь до появления ключа.
                        defaultValue: 'Show more ({{shown}} of {{total}})',
                      })}
                </button>
              )}
            </div>
          </section>

          {/* Панель переписки */}
          <section
            style={{
              display: isMobile && !selectedSession ? 'none' : 'flex',
              flex: 1,
              minWidth: 0,
              minHeight: isMobile ? '70vh' : 0,
              flexDirection: 'column',
              background: 'var(--surface-bg)',
              border: '1px solid var(--color-border)',
              borderRadius: 'var(--radius-lg)',
              overflow: 'hidden',
            }}
          >
            {selectedSession ? (
              <>
                <div
                  className="card-header"
                  style={{
                    margin: 0,
                    padding: 'var(--space-3) var(--space-4)',
                    borderBottom: '1px solid var(--color-border)',
                    gap: 'var(--space-3)',
                    flexWrap: 'wrap',
                  }}
                >
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: 'var(--space-3)',
                      flex: 1,
                      minWidth: 0,
                    }}
                  >
                    {isMobile && (
                      <button
                        type="button"
                        className="btn btn-icon"
                        aria-label={t('buttons.back')}
                        title={t('buttons.back')}
                        style={iconButtonStyle}
                        onClick={() => setSelectedSession(null)}
                      >
                        <Icon name="back" size={20} />
                      </button>
                    )}
                    <div style={{ minWidth: 0 }}>
                      <h2
                        className="card-title"
                        style={{
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                          whiteSpace: 'nowrap',
                        }}
                      >
                        {t('settings.sessionWithId', { id: selectedSession.session_id })}
                      </h2>
                      <div
                        className="list-row-meta"
                        style={{
                          flexWrap: 'wrap',
                          justifyContent: 'flex-start',
                          gap: 'var(--space-2)',
                          marginTop: 'var(--space-1)',
                        }}
                      >
                        <span
                          style={{
                            overflow: 'hidden',
                            textOverflow: 'ellipsis',
                            whiteSpace: 'nowrap',
                            maxWidth: isMobile ? '140px' : 'none',
                          }}
                        >
                          {t('settings.visitorWithId', {
                            id: selectedSession.visitor_id,
                          })}
                        </span>
                        {/* #72/#73: prechat/offline-form сохранили контакт на сессии.
                         * Показываем оба поля из payload — ничего не выдумываем. */}
                        {selectedSession.contact_name && (
                          <span
                            data-testid="session-contact-name"
                            style={{
                              overflow: 'hidden',
                              textOverflow: 'ellipsis',
                              whiteSpace: 'nowrap',
                              maxWidth: isMobile ? '140px' : 'none',
                            }}
                          >
                            {selectedSession.contact_name}
                          </span>
                        )}
                        {selectedSession.contact_email && (
                          <span
                            data-testid="session-contact-email"
                            style={{
                              overflow: 'hidden',
                              textOverflow: 'ellipsis',
                              whiteSpace: 'nowrap',
                              maxWidth: isMobile ? '180px' : 'none',
                            }}
                          >
                            {selectedSession.contact_email}
                          </span>
                        )}
                        {(selectedSession.visitor_country ||
                          selectedSession.visitor_city) && (
                          <span className="badge badge-neutral">
                            {selectedSession.visitor_city ||
                              selectedSession.visitor_country}
                          </span>
                        )}
                        <span className={statusBadgeClass(selectedSession.status)}>
                          {statusLabel(selectedSession.status)}
                        </span>
                      </div>
                    </div>
                  </div>
                  <div className="page-actions" style={{ flexWrap: 'wrap' }}>
                    {/* #43: четыре явных действия. Reply — ответ без takeover;
                     * takeover/release/resolve — handoff-контракт; resolved → Reopen. */}
                    {selectedSession.status !== 'resolved' &&
                      selectedSession.status !== 'closed' && (
                        <>
                          <button
                            type="button"
                            className="btn btn-icon"
                            data-testid="session-action-reply"
                            aria-label={t('handoff.reply')}
                            title={t('handoff.reply')}
                            disabled={pendingAction !== null}
                            style={iconButtonStyle}
                            onClick={() => {
                              setReplyOpen((open) => !open)
                              setActionError(null)
                            }}
                          >
                            <Icon name="reply" size={16} />
                          </button>
                          {selectedSession.status === 'active' &&
                            selectedSession.mode !== 'human' && (
                              <button
                                type="button"
                                className="btn btn-icon"
                                data-testid="session-action-takeover"
                                aria-label={t('handoff.takeover')}
                                title={t('handoff.takeover')}
                                disabled={pendingAction !== null}
                                style={iconButtonStyle}
                                onClick={() => handleTakeover(selectedSession.id)}
                              >
                                <Icon name="user" size={16} />
                              </button>
                            )}
                          {selectedSession.mode === 'human' && (
                            <button
                              type="button"
                              className="btn btn-icon"
                              data-testid="session-action-release"
                              aria-label={t('handoff.release')}
                              title={t('handoff.release')}
                              disabled={pendingAction !== null}
                              style={iconButtonStyle}
                              onClick={() =>
                                void runSessionAction(selectedSession.id, 'release')
                              }
                            >
                              <Icon name="user-x" size={16} />
                            </button>
                          )}
                          {/* #43: действия — иконки (#65); основной текст — send композера. */}
                          <button
                            type="button"
                            className="btn btn-primary btn-icon"
                            data-testid="session-action-resolve"
                            aria-label={t('handoff.resolve')}
                            title={t('handoff.resolve')}
                            disabled={pendingAction !== null}
                            style={iconButtonStyle}
                            onClick={() =>
                              void runSessionAction(selectedSession.id, 'resolve')
                            }
                          >
                            <Icon name="check-circle" size={16} />
                          </button>
                        </>
                      )}
                    {selectedSession.status === 'resolved' && (
                      <button
                        type="button"
                        className="btn btn-icon"
                        data-testid="session-action-reopen"
                        aria-label={t('handoff.reopen')}
                        title={t('handoff.reopen')}
                        disabled={pendingAction !== null}
                        style={iconButtonStyle}
                        onClick={() =>
                          void runSessionAction(selectedSession.id, 'reopen')
                        }
                      >
                        <Icon name="rotate-ccw" size={16} />
                      </button>
                    )}
                    {/* #46: удалить всего посетителя, не одну сессию — одна транзакция.
                     * Опасное действие: danger-кнопка и confirm. */}
                    {selectedSession.visitor_id && (
                      <button
                        type="button"
                        className="btn btn-danger btn-icon"
                        data-testid="session-action-delete-visitor"
                        disabled={deletingVisitor}
                        aria-label={t('visitorDeletion.action')}
                        title={t('visitorDeletion.action')}
                        style={iconButtonStyle}
                        onClick={() =>
                          void handleDeleteVisitor(selectedSession.visitor_id!)
                        }
                      >
                        <Icon name="trash" size={16} />
                      </button>
                    )}
                    {!isMobile && (
                      <button
                        type="button"
                        className="btn btn-icon"
                        aria-label={t('knowledgeBases.actions.close')}
                        title={t('knowledgeBases.actions.close')}
                        style={iconButtonStyle}
                        onClick={() => setSelectedSession(null)}
                      >
                        <Icon name="close" size={20} />
                      </button>
                    )}
                  </div>
                </div>

                <div
                  style={{
                    flex: 1,
                    minHeight: 0,
                    overflow: 'auto',
                    padding: 'var(--space-4)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 'var(--space-3)',
                  }}
                >
                  {messages.length === 0 ? (
                    <div
                      style={{
                        margin: 'auto',
                        textAlign: 'center',
                        color: 'var(--fg-dim)',
                      }}
                    >
                      <p className="empty-title">{t('labels.noMessages')}</p>
                    </div>
                  ) : (
                    <>
                      {messages.map((msg) => {
                        const formattedAssistantContent =
                          msg.role === 'user'
                            ? null
                            : formatAssistantMessageContent(msg.content, msg.sources ?? [])

                        const isVisitor = msg.role === 'user'

                        return (
                          <div
                            key={msg.id}
                            style={{
                              display: 'flex',
                              justifyContent: isVisitor ? 'flex-end' : 'flex-start',
                            }}
                          >
                            <div
                              style={{
                                maxWidth: '75%',
                                minWidth: 0,
                                padding: 'var(--space-3) var(--space-4)',
                                borderRadius: 'var(--radius-lg)',
                                background: isVisitor
                                  ? 'var(--color-bg-tertiary)'
                                  : 'var(--color-accent-bg)',
                                border: '1px solid var(--color-border)',
                                color: 'var(--fg-strong)',
                              }}
                            >
                              <div
                                style={{
                                  fontSize: 'var(--text-xs)',
                                  fontWeight: 500,
                                  color: 'var(--fg-dim)',
                                  marginBottom: 'var(--space-1)',
                                }}
                              >
                                {isVisitor ? t('roles.visitor') : t('roles.agent')}
                              </div>
                              <div
                                style={{
                                  fontSize: 'var(--text-base)',
                                  lineHeight: 'var(--leading-relaxed)',
                                  whiteSpace: isVisitor ? 'pre-wrap' : undefined,
                                  wordBreak: 'break-word',
                                }}
                              >
                                {isVisitor ? (
                                  msg.content
                                ) : (
                                  <>
                                    <MarkdownRenderer
                                      content={
                                        formattedAssistantContent?.content ?? msg.content
                                      }
                                    />
                                    {formattedAssistantContent &&
                                      formattedAssistantContent.references.length > 0 && (
                                        <div
                                          style={{
                                            marginTop: 'var(--space-3)',
                                            paddingTop: 'var(--space-3)',
                                            borderTop:
                                              '1px solid var(--color-border)',
                                          }}
                                        >
                                          <div
                                            style={{
                                              fontSize: 'var(--text-xs)',
                                              fontWeight: 600,
                                              color: 'var(--fg-dim)',
                                              marginBottom: 'var(--space-2)',
                                            }}
                                          >
                                            {t('citations.references')}
                                          </div>
                                          <div
                                            style={{
                                              display: 'flex',
                                              flexDirection: 'column',
                                              gap: 'var(--space-2)',
                                            }}
                                          >
                                            {formattedAssistantContent.references.map(
                                              (reference) => (
                                                <a
                                                  key={reference.url}
                                                  href={reference.url}
                                                  target="_blank"
                                                  rel="noopener noreferrer"
                                                  style={{
                                                    color: 'var(--color-accent-primary)',
                                                    fontSize: 'var(--text-sm)',
                                                    fontWeight: 500,
                                                    wordBreak: 'break-word',
                                                  }}
                                                >
                                                  {reference.title}
                                                </a>
                                              ),
                                            )}
                                          </div>
                                        </div>
                                      )}
                                  </>
                                )}
                              </div>
                              <div
                                style={{
                                  display: 'flex',
                                  alignItems: 'center',
                                  justifyContent: 'space-between',
                                  flexWrap: 'wrap',
                                  gap: 'var(--space-2)',
                                  marginTop: 'var(--space-2)',
                                }}
                              >
                                <span
                                  style={{
                                    fontSize: 'var(--text-xs)',
                                    color: 'var(--fg-dim)',
                                  }}
                                >
                                  {formatTime(msg.created_at)}
                                </span>
                                {/* #42: слабый ответ — процент mono; NULL = нет сигнала retrieval, тире. */}
                                {!isVisitor &&
                                  typeof msg.confidence === 'number' &&
                                  msg.confidence < LOW_CONFIDENCE_THRESHOLD && (
                                  <span
                                    className="badge badge-warning"
                                    data-testid={`message-confidence-${msg.id}`}
                                    aria-label={t('unanswered.confidenceLabel', {
                                      value: confidenceLabel(msg.confidence),
                                    })}
                                    title={t('unanswered.confidenceLabel', {
                                      value: confidenceLabel(msg.confidence),
                                    })}
                                  >
                                    <span className="mono">{confidenceLabel(msg.confidence)}</span>
                                  </span>
                                )}
                                {/* #60: FAQ по keyword-match ответил без вызова модели.
                                 * Метка смотрит на `matched_by`, не на `mode`: у scripted
                                 * MISS тот же `mode`, но без `matched_by`, текст —
                                 * извинение оператора; писать «автоответ из FAQ» было бы
                                 * ложью. Метка только у hit. */}
                                {!isVisitor &&
                                  msg.mode === 'scripted' &&
                                  msg.matched_by && (
                                  <span
                                    data-testid={`message-scripted-${msg.id}`}
                                    title={t('chat.scriptedNotice')}
                                    style={{
                                      fontSize: 'var(--text-xs)',
                                      color: 'var(--fg-dim)',
                                    }}
                                  >
                                    {t('chat.scriptedNotice')}
                                  </span>
                                )}
                                {/* #42: клик → кураторская пара; вопрос берёт бэкенд из предыдущего user message. */}
                                {!isVisitor && msg.is_unanswered && (
                                  <button
                                    type="button"
                                    className="btn btn-ghost btn-icon"
                                    data-testid={`add-to-qa-${msg.id}`}
                                    aria-label={t('unanswered.addToQaLabel', {
                                      preview: msg.content.slice(0, 40),
                                    })}
                                    title={t('unanswered.addToQaLabel', {
                                      preview: msg.content.slice(0, 40),
                                    })}
                                    disabled={qaFromMessageSaving === msg.id}
                                    aria-busy={qaFromMessageSaving === msg.id}
                                    style={iconButtonStyle}
                                    onClick={() => void handleAddToQa(msg.id)}
                                  >
                                    {qaFromMessageSaving === msg.id ? (
                                      <div
                                        className="spinner"
                                        style={{ width: '14px', height: '14px' }}
                                      />
                                    ) : (
                                      <Icon name="plus" size={16} />
                                    )}
                                  </button>
                                )}
                                {!isVisitor && (
                                  <button
                                    type="button"
                                    className="btn btn-ghost btn-icon"
                                    data-testid={`revise-answer-${msg.id}`}
                                    aria-label={t('reviseAnswer.actionLabel', {
                                      preview: msg.content.slice(0, 40),
                                    })}
                                    title={t('reviseAnswer.actionLabel', {
                                      preview: msg.content.slice(0, 40),
                                    })}
                                    style={iconButtonStyle}
                                    onClick={() => openRevise(msg.content)}
                                  >
                                    <Icon name="edit" size={16} />
                                  </button>
                                )}
                              </div>
                            </div>
                          </div>
                        )
                      })}
                      <div ref={messagesEndRef} />
                    </>
                  )}
                </div>

                {/* #43: композер Reply — ответ без takeover; POST `/reply`, mode=human. */}
                {replyOpen &&
                  selectedSession.status !== 'resolved' &&
                  selectedSession.status !== 'closed' && (
                    <div
                      data-testid="session-reply-composer"
                      style={{
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 'var(--space-2)',
                        padding: 'var(--space-3) var(--space-4)',
                        borderTop: '1px solid var(--color-border)',
                        background: 'var(--color-bg-panel)',
                      }}
                    >
                      {/* #74: пикер макросов — поиск по сохранённым ответам воркспейса;
                       * вставка тела в позицию каретки. */}
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-2)' }}>
                        <div className="page-actions" style={{ justifyContent: 'flex-start' }}>
                          <button
                            type="button"
                            className="btn btn-secondary"
                            data-testid="session-macro-picker-toggle"
                            aria-expanded={macroPickOpen}
                            aria-label={t('macros.pickerToggle')}
                            title={t('macros.pickerToggle')}
                            onClick={toggleMacroPicker}
                          >
                            <Icon name="reply" size={16} />
                            {t('macros.pickerToggle')}
                          </button>
                        </div>

                        {macroPickOpen && (
                          <div
                            data-testid="session-macro-picker"
                            style={{
                              border: '1px solid var(--color-border)',
                              borderRadius: 'var(--radius-md)',
                              background: 'var(--surface-bg)',
                              padding: 'var(--space-2)',
                              display: 'flex',
                              flexDirection: 'column',
                              gap: 'var(--space-2)',
                            }}
                          >
                            <input
                              className="input"
                              type="search"
                              aria-label={t('macros.searchPlaceholder')}
                              placeholder={t('macros.searchPlaceholder')}
                              value={macroSearch}
                              onChange={(e) => setMacroSearch(e.target.value)}
                            />

                            {macroError && (
                              <p role="alert" className="field-error">
                                {macroError}
                              </p>
                            )}

                            {macrosLoading ? (
                              <p className="field-hint" aria-busy="true">
                                {t('status.loading')}
                              </p>
                            ) : filteredMacros.length === 0 ? (
                              <p
                                className="field-hint"
                                data-testid="session-macro-empty"
                              >
                                {t('macros.emptyPicker')}
                              </p>
                            ) : (
                              <ul className="list" data-testid="session-macro-list">
                                {filteredMacros.map((macro) => (
                                  <li key={macro.id} className="list-row">
                                    <button
                                      type="button"
                                      className="list-row-main"
                                      data-testid={`session-macro-${macro.id}`}
                                      aria-label={t('macros.insertLabel', {
                                        name: macro.name,
                                      })}
                                      style={{
                                        background: 'transparent',
                                        border: 'none',
                                        padding: 0,
                                        textAlign: 'left',
                                        cursor: 'pointer',
                                      }}
                                      onClick={() => insertMacro(macro)}
                                    >
                                      <span className="list-row-title">{macro.name}</span>
                                      <span className="list-row-description">
                                        {macro.body}
                                      </span>
                                    </button>
                                  </li>
                                ))}
                              </ul>
                            )}
                          </div>
                        )}
                      </div>

                      <div
                        style={{
                          display: 'flex',
                          gap: 'var(--space-2)',
                          alignItems: 'stretch',
                          flexWrap: isMobile ? 'wrap' : 'nowrap',
                        }}
                      >
                        {/* textarea, не input: тело макроса многострочное, каретка после вставки. */}
                        <textarea
                          ref={replyTextareaRef}
                          className="input textarea"
                          rows={2}
                          aria-label={t('handoff.replyPlaceholder')}
                          value={replyDraft}
                          onChange={(e) => setReplyDraft(e.target.value)}
                          placeholder={t('handoff.replyPlaceholder')}
                          disabled={pendingAction === 'reply'}
                          style={{ flex: 1, minWidth: 0 }}
                        />
                        <button
                          type="button"
                          className="btn btn-primary btn-icon"
                          data-testid="session-reply-send"
                          aria-label={t('handoff.sendReply')}
                          title={t('handoff.sendReply')}
                          onClick={() => void handleReply()}
                          disabled={
                            pendingAction === 'reply' || !replyDraft.trim()
                          }
                        >
                          {pendingAction === 'reply' ? (
                            <div className="spinner" style={{ width: '14px', height: '14px' }} />
                          ) : (
                            <Icon name="send" size={16} />
                          )}
                        </button>
                        <button
                          type="button"
                          className="btn btn-ghost btn-icon"
                          aria-label={t('buttons.cancel')}
                          title={t('buttons.cancel')}
                          style={iconButtonStyle}
                          onClick={() => {
                            setReplyOpen(false)
                            setReplyDraft('')
                          }}
                        >
                          <Icon name="close" size={16} />
                        </button>
                      </div>
                    </div>
                  )}

                {actionError && (
                  <p
                    role="alert"
                    className="field-error"
                    data-testid="session-action-error"
                    style={{ margin: 0, padding: 'var(--space-2) var(--space-4)' }}
                  >
                    {actionError}
                  </p>
                )}

                {(selectedSession.status === 'taken_over' ||
                  selectedSession.mode === 'human') && (
                  <div
                    style={{
                      display: 'flex',
                      gap: 'var(--space-2)',
                      alignItems: 'stretch',
                      padding: 'var(--space-3) var(--space-4)',
                      borderTop: '1px solid var(--color-border)',
                      background: 'var(--color-bg-panel)',
                    }}
                  >
                    <input
                      className="input"
                      type="text"
                      aria-label={t('placeholders.enterMessage')}
                      value={inputValue}
                      onChange={(e) => setInputValue(e.target.value)}
                      onKeyPress={(e) => e.key === 'Enter' && handleSend()}
                      placeholder={t('placeholders.enterMessage')}
                      disabled={sendingMessage}
                      style={{ flex: 1, minWidth: 0 }}
                    />
                    <button
                      type="button"
                      className="btn btn-primary"
                      onClick={handleSend}
                      disabled={sendingMessage || !inputValue.trim()}
                    >
                      {sendingMessage ? (
                        <div className="spinner" />
                      ) : (
                        <>
                          {t('buttons.send')}
                          <Icon name="send" size={18} />
                        </>
                      )}
                    </button>
                  </div>
                )}
              </>
            ) : (
              <div className="empty" style={{ border: 'none', flex: 1 }}>
                <p className="empty-title">{t('labels.selectSession')}</p>
                <p className="empty-description">{t('labels.selectSessionDesc')}</p>
              </div>
            )}
          </section>
        </div>

        {/* #42: созданная пара в тосте — подтверждение, что вопрос попал в индекс. */}
        {(qaFromMessageSaved || qaFromMessageError) && (
          <div
            className={
              qaFromMessageError ? 'toast toast-error' : 'toast toast-success'
            }
            role={qaFromMessageError ? 'alert' : 'status'}
            aria-live="polite"
            data-testid="add-to-qa-result"
            style={{
              position: 'fixed',
              right: 'var(--space-6)',
              bottom: 'var(--space-6)',
              zIndex: 70,
            }}
          >
            <span className="toast-description">
              {qaFromMessageError ? (
                qaFromMessageError
              ) : (
                <>
                  {t('unanswered.addedToQa')}
                  {qaFromMessageSaved ? (
                    <span className="mono"> {qaFromMessageSaved}</span>
                  ) : null}
                </>
              )}
            </span>
            <button
              type="button"
              className="btn btn-ghost btn-icon"
              aria-label={t('knowledgeBases.actions.close')}
              title={t('knowledgeBases.actions.close')}
              onClick={() => {
                setQaFromMessageSaved(null)
                setQaFromMessageError(null)
              }}
            >
              <Icon name="close" size={16} />
            </button>
          </div>
        )}

        {/* #46: что именно удалили — счётчики строк, не «готово» без деталей. */}
        {(visitorDeletionResult || visitorDeletionError) && (
          <div
            className={
              visitorDeletionError ? 'toast toast-error' : 'toast toast-success'
            }
            role={visitorDeletionError ? 'alert' : 'status'}
            aria-live="polite"
            data-testid="visitor-deletion-result"
            style={{
              position: 'fixed',
              right: 'var(--space-6)',
              bottom: 'var(--space-6)',
              zIndex: 70,
            }}
          >
            <span className="toast-description">
              {visitorDeletionError ?? visitorDeletionResult}
            </span>
            <button
              type="button"
              className="btn btn-ghost btn-icon"
              aria-label={t('knowledgeBases.actions.close')}
              title={t('knowledgeBases.actions.close')}
              onClick={() => {
                setVisitorDeletionResult(null)
                setVisitorDeletionError(null)
              }}
            >
              <Icon name="close" size={16} />
            </button>
          </div>
        )}

        {reviseSaved && (
          <div
            className="toast toast-success"
            role="status"
            aria-live="polite"
            data-testid="revise-answer-saved"
            style={{ position: 'fixed', right: 'var(--space-6)', bottom: 'var(--space-6)', zIndex: 70 }}
          >
            <span className="toast-description">{reviseSaved}</span>
            <button
              type="button"
              className="btn btn-ghost btn-icon"
              aria-label={t('knowledgeBases.actions.close')}
              title={t('knowledgeBases.actions.close')}
              onClick={() => setReviseSaved(null)}
            >
              <Icon name="close" size={16} />
            </button>
          </div>
        )}

        {reviseOpen && (
          <div
            style={{
              position: 'fixed',
              inset: 0,
              zIndex: 9999,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              padding: 'var(--space-4)',
              overflowY: 'auto',
            }}
            onClick={closeRevise}
          >
            <div className="sheet-backdrop" aria-hidden="true" />
            <div
              className="sheet"
              role="dialog"
              aria-modal="true"
              aria-labelledby="revise-answer-title"
              data-testid="revise-answer-sheet"
              style={{
                position: 'relative',
                maxWidth: '560px',
                width: '100%',
                minWidth: 0,
                maxHeight: 'calc(100vh - var(--space-8))',
                borderRadius: 'var(--radius-lg)',
              }}
              onClick={(event) => event.stopPropagation()}
            >
              <div className="sheet-header">
                <div style={{ minWidth: 0 }}>
                  <h2 id="revise-answer-title" className="card-title">
                    {t('reviseAnswer.title')}
                  </h2>
                  <p className="field-hint" style={{ marginTop: 'var(--space-1)' }}>
                    {t('reviseAnswer.description')}
                  </p>
                </div>
                <button
                  type="button"
                  className="btn btn-icon"
                  aria-label={t('knowledgeBases.actions.close')}
                  title={t('knowledgeBases.actions.close')}
                  onClick={closeRevise}
                >
                  <Icon name="close" size={16} />
                </button>
              </div>

              <div className="sheet-body">
                <div className="field" style={{ marginBottom: 0 }}>
                  <label className="field-label" htmlFor="revise-answer-text">
                    {t('reviseAnswer.label')}
                  </label>
                  <textarea
                    id="revise-answer-text"
                    className="input textarea"
                    value={reviseDraft}
                    onChange={(event) => {
                      setReviseDraft(event.target.value);
                      setReviseError(null);
                    }}
                    rows={6}
                    placeholder={t('reviseAnswer.placeholder')}
                  />
                  {reviseError && (
                    <p role="alert" className="field-error">
                      {reviseError}
                    </p>
                  )}
                </div>
              </div>

              <div className="sheet-footer">
                <button
                  type="button"
                  className="btn btn-ghost btn-icon"
                  aria-label={t('buttons.cancel')}
                  title={t('buttons.cancel')}
                  onClick={closeRevise}
                >
                  <Icon name="close" size={16} />
                </button>
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={handleReviseSubmit}
                  disabled={reviseSaving}
                  aria-busy={reviseSaving}
                >
                  {reviseSaving ? (
                    <div className="spinner" style={{ width: '14px', height: '14px' }} />
                  ) : null}
                  {t('reviseAnswer.submit')}
                </button>
              </div>
            </div>
          </div>
        )}
      </div>
    </AdminLayout>
  )
}
