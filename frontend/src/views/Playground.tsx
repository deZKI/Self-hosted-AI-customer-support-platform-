'use client';

import { useState, useEffect, useCallback, useRef } from 'react';
import type { KeyboardEvent } from 'react';
import { flushSync } from 'react-dom';
import { useTranslation } from 'react-i18next';
import { useParams, useSearchParams } from 'react-router-dom';
import { api } from '../services/api'
import type { Agent as ApiAgent, ChatRequest, Source, StreamDoneMeta, UsageInfo } from '../services/api';
import AdminLayout from '../components/AdminLayout';
import AISettingsForm from '../components/AISettingsForm';
import ChatPanel from '../components/ChatPanel';
import type { Message as ChatPanelMessage, Agent as ChatPanelAgent } from '../components/ChatPanel';
import { useMediaQuery } from '../hooks/useMediaQuery';
import { MAX_MESSAGE_LENGTH } from '../lib/limits';

interface ChatParamOverrides {
  temperature: number;
  max_tokens: number;
}

type PlaygroundTab = 'settings' | 'chat';

/* Порядок вкладок = порядок в DOM («Настройки» перед «Тест»);
 * дефолт — «Тест», это частое действие. */
const TAB_ORDER: PlaygroundTab[] = ['settings', 'chat'];

export default function Playground() {
  const { t, i18n } = useTranslation('common');
  const { agentId: routeAgentId } = useParams<{ agentId?: string }>();
  const [searchParams, setSearchParams] = useSearchParams();
  /* Свой брейкпоинт вкладок: две колонки с 1025px в index.css;
   * useIsMobile 768px — только shell. */
  const isNarrow = useMediaQuery('(max-width: 1024px)');
  const tab: PlaygroundTab =
    searchParams.get('tab') === 'settings' ? 'settings' : 'chat';
  const settingsTabRef = useRef<HTMLButtonElement>(null);
  const chatTabRef = useRef<HTMLButtonElement>(null);
  const [agentId, setAgentId] = useState<string | null>(null);
  const [agent, setAgent] = useState<ChatPanelAgent | null>(null);
  const [messages, setMessages] = useState<ChatPanelMessage[]>([]);
  const [input, setInput] = useState('');
  const [isLoading, setIsLoading] = useState(false);
  const [sessionId, setSessionId] = useState<string | undefined>();
  const [isSettingsSaving, setIsSettingsSaving] = useState(false);
  // #66: нет ключа — баннер, keyword path отвечает; send не блокируем.
  const [apiKeySet, setApiKeySet] = useState<boolean | null>(null);
  const [saveStatus, setSaveStatus] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle');
  const [chatParams, setChatParams] = useState<ChatParamOverrides>({
    temperature: 0.7,
    max_tokens: 1024,
  });
  const savedTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const streamingMessageClientIdRef = useRef<number | null>(null);
  const nextMessageClientIdRef = useRef(0);
  const streamAbortControllerRef = useRef<AbortController | null>(null);
  const streamRequestIdRef = useRef(0);

  useEffect(() => {
    loadDefaultAgent();
  }, [routeAgentId]);

  const loadDefaultAgent = async () => {
    try {
      const pathAgentId = typeof window !== 'undefined'
        ? window.location.pathname.match(/\/agents\/([^/]+)/)?.[1]
        : undefined;
      const currentAgentId = routeAgentId || pathAgentId;
      if (!currentAgentId) return;
      const data = await api.getAgent(currentAgentId);
      setAgent(data);
      setAgentId(data.id);
      const hasApiKey = Boolean(data.api_key_set);
      setApiKeySet(hasApiKey);
      setChatParams({
        temperature: data.temperature,
        max_tokens: data.max_tokens,
      });
    } catch (error) {
      console.error('Failed to load default agent:', error);
    }
  };

  const getErrorMessage = useCallback((error: unknown): string => {
    if (!(error instanceof Error)) {
      return t('errors.unknown');
    }

    const errorMessage = error.message.toLowerCase();

    /* `ChatRequest.message` ограничен MAX_MESSAGE_LENGTH, `422 string_too_long`.
     * Раньше уходило в `errors.aiApiError` — ловим раньше веток провайдера. */
    if (
      errorMessage.includes('string_too_long') ||
      errorMessage.includes('too_long') ||
      (errorMessage.includes('422') && errorMessage.includes('message'))
    ) {
      return t('errors.messageTooLong', { max: MAX_MESSAGE_LENGTH });
    }

    // Ошибки AI API
    if (errorMessage.includes('api key') || errorMessage.includes('401') || errorMessage.includes('unauthorized')) {
      if (errorMessage.includes('jina')) {
        return t('errors.jinaApiKeyInvalid');
      }
      return t('errors.aiApiKeyInvalid');
    }

    if (errorMessage.includes('timeout') || errorMessage.includes('etimedout')) {
      if (errorMessage.includes('jina')) {
        return t('errors.jinaApiTimeout');
      }
      return t('errors.aiApiTimeout');
    }

    if (errorMessage.includes('rate limit') || errorMessage.includes('429')) {
      if (errorMessage.includes('jina')) {
        return t('errors.jinaApiRateLimit');
      }
      return t('errors.aiApiRateLimit');
    }

    if (errorMessage.includes('quota') || errorMessage.includes('insufficient') || errorMessage.includes('billing')) {
      return t('errors.aiApiInsufficientQuota');
    }

    if (errorMessage.includes('model') && (errorMessage.includes('not found') || errorMessage.includes('does not exist'))) {
      return t('errors.aiApiModelNotFound');
    }

    // Ошибки Jina
    if (errorMessage.includes('jina') || errorMessage.includes('embedding')) {
      return t('errors.jinaApiError');
    }

    // Rate limit нашего бэкенда
    if (errorMessage.includes('rate_limit_exceeded') || errorMessage.includes('conversation limit')) {
      return t('errors.rateLimitExceeded');
    }

    // API-ключ не настроен
    if (errorMessage.includes('no api key') || errorMessage.includes('not configured')) {
      return t('errors.noApiKeyConfigured');
    }

    // Сетевая ошибка
    if (errorMessage.includes('network') || errorMessage.includes('fetch') || errorMessage.includes('connection')) {
      return t('errors.networkError');
    }

    return t('errors.aiApiError');
  }, [t]);

  const handleSendMessage = useCallback(async () => {
    const effectiveAgentId = agentId || agent?.id || null;
    // #66: без ключа send не блокируем — бэкенд отдаёт keyword path при
    // `preview: true`; баннер объясняет, кто ответит.
    if (!input.trim() || isLoading || isSettingsSaving || !effectiveAgentId) return;

    streamAbortControllerRef.current?.abort();
    const abortController = new AbortController();
    streamAbortControllerRef.current = abortController;
    const requestId = ++streamRequestIdRef.current;

    const currentInput = input;
    const userMessageClientId = ++nextMessageClientIdRef.current;
    const streamingMessageClientId = ++nextMessageClientIdRef.current;

    const userMessage: ChatPanelMessage = {
      clientId: userMessageClientId,
      role: 'user',
      content: currentInput,
      timestamp: new Date(),
    };

    const streamingMessage: ChatPanelMessage = {
      clientId: streamingMessageClientId,
      role: 'assistant',
      content: '',
      sources: [],
      isStreaming: true,
      timestamp: new Date(),
    };

    let streamSources: Source[] = [];

    const isStaleRequest = () => requestId !== streamRequestIdRef.current;

    const updateStreamingMessage = (
      updater: (message: ChatPanelMessage) => ChatPanelMessage,
      options?: { sync?: boolean }
    ) => {
      if (isStaleRequest()) {
        return;
      }

      const applyUpdate = () => {
        setMessages(prev => {
          const index = prev.findIndex(message => message.clientId === streamingMessageClientId);
          if (index === -1) {
            return prev;
          }

          const next = [...prev];
          next[index] = updater(next[index]);
          return next;
        });
      };

      if (options?.sync) {
        flushSync(applyUpdate);
      } else {
        applyUpdate();
      }
    };

    const finalizeStreamingMessage = (meta?: StreamDoneMeta, usage?: UsageInfo | null) => {
      if (isStaleRequest()) {
        return;
      }

      if (meta?.session_id) {
        setSessionId(meta.session_id);
      }

      if (meta?.taken_over) {
        setMessages(prev => prev.filter(message => message.clientId !== streamingMessageClientId));
        streamingMessageClientIdRef.current = null;
        return;
      }

      setMessages(prev => {
        const index = prev.findIndex(message => message.clientId === streamingMessageClientId);
        if (index === -1) {
          return prev;
        }

        const next = [...prev];
        next[index] = {
          ...next[index],
          sources: streamSources,
          usage: usage ?? meta?.usage ?? undefined,
          isStreaming: false,
          thinkingElapsed: undefined,
        };
        return next;
      });

      streamingMessageClientIdRef.current = null;
    };

    streamingMessageClientIdRef.current = streamingMessageClientId;
    setMessages(prev => [...prev, userMessage, streamingMessage]);
    setInput('');
    setIsLoading(true);

    try {
      const request: ChatRequest = {
        agent_id: effectiveAgentId,
        message: currentInput,
        locale: i18n.language,
        session_id: sessionId,
        params: {
          temperature: chatParams.temperature,
          max_tokens: chatParams.max_tokens,
        },
        /* #66: preview только с admin bearer; агент без ключа — keyword path. */
        preview: true,
      };

      await api.streamChat(request, {
        onSources: (sources) => {
          if (isStaleRequest()) {
            return;
          }
          streamSources = sources;
          updateStreamingMessage(message => ({
            ...message,
            sources,
          }));
        },
        onThinking: (elapsed) => {
          if (isStaleRequest()) {
            return;
          }
          updateStreamingMessage(message => ({
            ...message,
            thinkingElapsed: elapsed,
          }));
        },
        onThinkingDone: () => {
          if (isStaleRequest()) {
            return;
          }
          updateStreamingMessage(message => ({
            ...message,
            thinkingElapsed: undefined,
          }));
        },
        onContent: (chunk) => {
          if (isStaleRequest()) {
            return;
          }
          updateStreamingMessage(message => ({
            ...message,
            content: message.content + chunk,
            thinkingElapsed: undefined,
          }), { sync: true });
        },
        onDone: (meta) => {
          finalizeStreamingMessage(meta);
        },
        onError: (error) => {
          throw new Error(error);
        },
      }, {
        signal: abortController.signal,
      });
    } catch (error) {
      if (abortController.signal.aborted || isStaleRequest()) {
        return;
      }

      const fallbackError = getErrorMessage(error);
      setMessages(prev => prev.filter(message => message.clientId !== streamingMessageClientId));
      streamingMessageClientIdRef.current = null;
      const errorMessage: ChatPanelMessage = {
        role: 'assistant',
        content: fallbackError,
        timestamp: new Date(),
      };
      setMessages(prev => [...prev, errorMessage]);
    } finally {
      if (streamAbortControllerRef.current === abortController) {
        streamAbortControllerRef.current = null;
      }
      if (!isStaleRequest()) {
        setIsLoading(false);
      }
    }
  }, [input, isLoading, isSettingsSaving, agentId, agent?.id, chatParams, sessionId, i18n.language, getErrorMessage]);

  const handleClearChat = useCallback(() => {
    if (confirm(t('playground.confirmClear'))) {
      streamAbortControllerRef.current?.abort();
      streamAbortControllerRef.current = null;
      streamRequestIdRef.current += 1;
      streamingMessageClientIdRef.current = null;
      setIsLoading(false);
      setMessages([]);
      setSessionId(undefined);
    }
  }, [t]);

  const handleInputChange = useCallback((value: string) => {
    // Лимит в state: ChatPanel без `maxLength` — единая точка для ввода/paste/prefill.
    setInput(value.slice(0, MAX_MESSAGE_LENGTH));
  }, []);

  const handleSettingsSave = useCallback((updatedAgent?: ApiAgent) => {
    if (updatedAgent) {
      setAgent(updatedAgent);
      setAgentId(updatedAgent.id);
      setApiKeySet(Boolean(updatedAgent.api_key_set));
      setChatParams({
        temperature: updatedAgent.temperature,
        max_tokens: updatedAgent.max_tokens,
      });
    }

    setSaveStatus('saved');
    if (savedTimerRef.current) {
      clearTimeout(savedTimerRef.current);
    }
    savedTimerRef.current = setTimeout(() => {
      setSaveStatus('idle');
    }, 2000);
  }, []);

  const handleSettingsSaveError = useCallback(() => {
    setSaveStatus('error');
    if (savedTimerRef.current) {
      clearTimeout(savedTimerRef.current);
    }
    savedTimerRef.current = setTimeout(() => {
      setSaveStatus('idle');
    }, 2000);
  }, []);

  const handleSaveBusyChange = useCallback((busy: boolean) => {
    setIsSettingsSaving(busy);
    if (busy) {
      setSaveStatus('saving');
    }
  }, []);

  const selectTab = useCallback((next: PlaygroundTab) => {
    const params = new URLSearchParams(searchParams);
    params.set('tab', next);
    setSearchParams(params, { replace: true });
  }, [searchParams, setSearchParams]);

  const handleTabKeyDown = useCallback((event: KeyboardEvent<HTMLDivElement>) => {
    const index = TAB_ORDER.indexOf(tab);
    let next: PlaygroundTab | null = null;
    if (event.key === 'ArrowRight') {
      next = TAB_ORDER[(index + 1) % TAB_ORDER.length];
    } else if (event.key === 'ArrowLeft') {
      next = TAB_ORDER[(index - 1 + TAB_ORDER.length) % TAB_ORDER.length];
    } else if (event.key === 'Home') {
      next = TAB_ORDER[0];
    } else if (event.key === 'End') {
      next = TAB_ORDER[TAB_ORDER.length - 1];
    }
    if (!next) return;
    event.preventDefault();
    selectTab(next);
    (next === 'settings' ? settingsTabRef : chatTabRef).current?.focus();
  }, [tab, selectTab]);

  useEffect(() => {
    return () => {
      streamAbortControllerRef.current?.abort();
      streamAbortControllerRef.current = null;
      streamRequestIdRef.current += 1;
      if (savedTimerRef.current) {
        clearTimeout(savedTimerRef.current);
      }
    };
  }, []);

  /*
   * Два layout, один URL.
   *
   * ≤1024px: вкладки, одна панель (`?tab=`, дефолт chat), стрелки, `tabpanel`.
   * ≥1025px: обе колонки, `region` с заголовками; полоска вкладок скрыта,
   * `?tab=` только память с телефона. Оба mount — chat params без remount.
   */
  return (
    <AdminLayout>
      <div data-testid="playground-shell" className="admin-page playground-shell">
        <header className="page-header playground-header">
          <div className="playground-heading">
            <h1 className="page-title">{t('navigation.playground')}</h1>
            <p className="page-subtitle">{t('playground.testAiEffect')}</p>
          </div>
          <div
            data-testid="playground-tabs"
            className="playground-tabs"
            role="tablist"
            aria-label={t('navigation.playground')}
            onKeyDown={handleTabKeyDown}
            style={isNarrow ? undefined : { display: 'none' }}
          >
            <button
              ref={settingsTabRef}
              type="button"
              role="tab"
              id="playground-tab-settings"
              className="playground-tab"
              aria-selected={tab === 'settings'}
              aria-controls="playground-panel-settings"
              tabIndex={tab === 'settings' ? 0 : -1}
              onClick={() => selectTab('settings')}
            >
              {t('playground.tabSettings')}
            </button>
            <button
              ref={chatTabRef}
              type="button"
              role="tab"
              id="playground-tab-chat"
              className="playground-tab"
              aria-selected={tab === 'chat'}
              aria-controls="playground-panel-chat"
              tabIndex={tab === 'chat' ? 0 : -1}
              onClick={() => selectTab('chat')}
            >
              {t('playground.tabChat')}
            </button>
          </div>
        </header>

        {(isNarrow ? tab === 'settings' : true) && (
          <section
            data-testid="playground-pane-settings"
            id="playground-panel-settings"
            className="playground-panel playground-pane-settings"
            role={isNarrow ? 'tabpanel' : 'region'}
            aria-labelledby={
              isNarrow ? 'playground-tab-settings' : 'playground-settings-heading'
            }
          >
            <div className="playground-settings-column">
              <div className="card-header playground-settings-header">
                <h2 className="card-title" id="playground-settings-heading">
                  {t('navigation.aiSettings')}
                </h2>
                <div
                  role="status"
                  aria-live="polite"
                  className="playground-status"
                  data-state={saveStatus}
                >
                  {saveStatus === 'saving' && (
                    <>
                      <div className="spinner playground-status-spinner" />
                      <span>{t('status.saving')}</span>
                    </>
                  )}
                  {saveStatus === 'saved' && <span>{t('status.saved')}</span>}
                  {saveStatus === 'error' && <span>{t('status.error')}</span>}
                </div>
              </div>
              <AISettingsForm agentId={agentId || undefined} compact onSave={handleSettingsSave} onSaveError={handleSettingsSaveError} onChatParamsChange={setChatParams} onSaveBusyChange={handleSaveBusyChange} />
            </div>
          </section>
        )}

        {(isNarrow ? tab === 'chat' : true) && (
          <section
            data-testid="playground-pane-chat"
            id="playground-panel-chat"
            className="playground-panel playground-pane-chat"
            role={isNarrow ? 'tabpanel' : 'region'}
            aria-labelledby={
              isNarrow ? 'playground-tab-chat' : 'playground-chat-heading'
            }
          >
            {!isNarrow && (
              <div className="card-header playground-pane-header">
                <h2 className="card-title" id="playground-chat-heading">
                  {t('playground.tabChat')}
                </h2>
              </div>
            )}
            {/* #66: без ключа ответ идёт по keyword path; баннер что отвечает и
             * ссылка в настройки; пропадает после сохранения ключа. */}
            {apiKeySet === false && (
              <div
                role="status"
                className="playground-warning"
                data-testid="playground-no-model-banner"
              >
                <span>{t('playground.noModelBanner')}</span>
                {/* Ссылка на `?tab=settings` (новая вкладка, виден URL);
                    onClick — без полной перезагрузки в tabbed layout. */}
                <a
                  className="btn btn-ghost"
                  href="?tab=settings"
                  data-testid="playground-no-model-banner-action"
                  onClick={(event) => {
                    event.preventDefault();
                    selectTab('settings');
                  }}
                >
                  {t('playground.noModelBannerAction')}
                </a>
              </div>
            )}
            <ChatPanel
              messages={messages}
              input={input}
              isLoading={isLoading}
              isSettingsSaving={isSettingsSaving}
              maxMessageLength={MAX_MESSAGE_LENGTH}
              agent={agent}
              onInputChange={handleInputChange}
              onSendMessage={handleSendMessage}
              onClearChat={handleClearChat}
            />
            <div
              className="field-hint"
              data-testid="playground-message-count"
              style={{
                padding: '0 var(--space-4) var(--space-2)',
                textAlign: 'right',
              }}
            >
              {t('agents.characterCount', {
                count: input.length,
                max: MAX_MESSAGE_LENGTH,
              })}
            </div>
          </section>
        )}
      </div>
    </AdminLayout>
  );
}
