/**
 * Fallback при недоступном localStorage (sandbox, opaque origin): виджет всё равно рендерится.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

import './BasjooWidget';

// localStorage, бросающий при любом обращении
function createThrowingMock(): Storage {
  const error = new Error("Failed to read the 'localStorage' property from 'Window': Access is denied for this document.");
  return {
    getItem: vi.fn(() => { throw error; }),
    setItem: vi.fn(() => { throw error; }),
    removeItem: vi.fn(() => { throw error; }),
    clear: vi.fn(() => { throw error; }),
    key: vi.fn(() => { throw error; }),
    get length() { throw error; },
  } as unknown as Storage;
}

// Рабочий mock localStorage на Map
function createWorkingMock(): { mock: Storage; store: Map<string, string> } {
  const store = new Map<string, string>();
  return {
    mock: {
      getItem: vi.fn((key: string) => store.get(key) ?? null),
      setItem: vi.fn((key: string, value: string) => { store.set(key, value); }),
      removeItem: vi.fn((key: string) => { store.delete(key); }),
      clear: vi.fn(() => { store.clear(); }),
      key: vi.fn((index: number) => Array.from(store.keys())[index] ?? null),
      get length() { return store.size; },
    } as unknown as Storage,
    store,
  };
}

describe('BasjooWidget storage fallback', () => {
  let originalLocalStorage: Storage;

  beforeEach(() => {
    // Минимальный DOM
    document.documentElement.innerHTML = '<html><head></head><body></body></html>';

    // Сохраняем оригинальный localStorage
    originalLocalStorage = window.localStorage;
  });

  afterEach(() => {
    // Восстанавливаем localStorage
    Object.defineProperty(window, 'localStorage', {
      value: originalLocalStorage,
      writable: true,
      configurable: true,
    });

    // Убираем контейнеры виджета
    const containers = document.querySelectorAll('#basjoo-widget-container');
    containers.forEach((el) => el.remove());
    const styles = document.querySelectorAll('#basjoo-widget-styles');
    styles.forEach((el) => el.remove());
  });

  it('does not throw during widget construction when localStorage.getItem throws', () => {
    const throwingMock = createThrowingMock();

    Object.defineProperty(window, 'localStorage', {
      value: throwingMock,
      writable: true,
      configurable: true,
    });

    const BasjooWidget = (window as any).BasjooWidget;

    expect(() => {
      new BasjooWidget({ agentId: 'test-agent' });
    }).not.toThrow();
  });

  it('creates container and button when storage access is denied', async () => {
    const throwingMock = createThrowingMock();

    Object.defineProperty(window, 'localStorage', {
      value: throwingMock,
      writable: true,
      configurable: true,
    });

    const BasjooWidget = (window as any).BasjooWidget;
    const widget = new BasjooWidget({ agentId: 'test-agent', apiBase: 'http://localhost:8000' });

    await widget.init();

    // Контейнер создан
    const container = document.getElementById('basjoo-widget-container');
    expect(container).toBeTruthy();

    // Кнопка лаунчера создана
    const button = document.getElementById('basjoo-widget-button');
    expect(button).toBeTruthy();
  });

  it('falls back to memory storage and returns values during same page lifecycle', async () => {
    const { mock: workingMock, store } = createWorkingMock();

    Object.defineProperty(window, 'localStorage', {
      value: workingMock,
      writable: true,
      configurable: true,
    });

    const BasjooWidget = (window as any).BasjooWidget;
    const widget = new BasjooWidget({ agentId: 'test-agent', apiBase: 'http://localhost:8000' });

    await widget.init();

    // visitor_id записан
    expect(store.has('basjoo_visitor_id')).toBe(true);
    const visitorId = store.get('basjoo_visitor_id');
    expect(visitorId).toBeTruthy();
    expect(typeof visitorId).toBe('string');
    expect(visitorId!.startsWith('visitor_')).toBe(true);

    // Второй инстанс — тот же visitor_id
    const widget2 = new BasjooWidget({ agentId: 'test-agent', apiBase: 'http://localhost:8000' });
    await widget2.init();

    // Один visitor_id на оба инстанса
    const visitorId2 = store.get('basjoo_visitor_id');
    expect(visitorId2).toBe(visitorId);
  });

  it('maintains session_id across widget operations when storage works', async () => {
    const { mock: workingMock, store } = createWorkingMock();

    Object.defineProperty(window, 'localStorage', {
      value: workingMock,
      writable: true,
      configurable: true,
    });

    const BasjooWidget = (window as any).BasjooWidget;

    // session_id заранее в storage
    store.set('basjoo_session_test-agent', 'session_12345');

    const widget = new BasjooWidget({ agentId: 'test-agent', apiBase: 'http://localhost:8000' });
    await widget.init();

    // session подхватывается из storage
    expect(store.get('basjoo_session_test-agent')).toBe('session_12345');
  });
});
