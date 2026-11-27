'use client';

import { useState, useRef, useEffect, useCallback } from 'react';
import { createPortal } from 'react-dom';
import { useIsMobile } from '../hooks/useMediaQuery';
import { Icon } from './Icon';

interface HelpTooltipProps {
  title: string;
  content: string | string[];
  position?: 'top' | 'bottom' | 'left' | 'right';
  size?: 'xs' | 'sm' | 'md' | 'lg';
}

/**
 * Единый компонент подсказки («?» рядом с меткой).
 *
 * Почему Portal: иначе родитель с overflow:hidden обрезает панель.
 * Почему автосдвиг позиции: иначе у края viewport подсказка уходит за экран.
 *
 * Restyle (spec §20): триггер — общий `.btn .btn-icon` (на мобиле tap-target
 * 44px через `iconButtonStyle`), панель — popover на токенах. Portal,
 * hover/click/focus, Escape/blur и детект границ viewport не менялись.
 */
export default function HelpTooltip({
  title,
  content,
  position = 'top',
  size = 'md'
}: HelpTooltipProps) {
  const [isVisible, setIsVisible] = useState(false);
  const [isHovered, setIsHovered] = useState(false);
  const [mounted, setMounted] = useState(false);
  const [adjustedPosition, setAdjustedPosition] = useState(position);
  const [tooltipStyle, setTooltipStyle] = useState<React.CSSProperties>({});
  const tooltipRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const isMobile = useIsMobile();

  const contentArray = Array.isArray(content) ? content : [content];

  // Считаем позицию панели относительно триггера и свободного места у краёв.
  const calculatePosition = useCallback(() => {
    if (!triggerRef.current) return;

    const triggerRect = triggerRef.current.getBoundingClientRect();
    const tooltipWidth = 320; // minWidth + padding
    const tooltipHeight = 150; // оценка высоты до измерения DOM
    const gap = 8;
    const padding = 16; // отступ от края viewport

    let newPosition = position;
    let style: React.CSSProperties = {};

    const spaceTop = triggerRect.top - padding;
    const spaceBottom = window.innerHeight - triggerRect.bottom - padding;
    const spaceLeft = triggerRect.left - padding;
    const spaceRight = window.innerWidth - triggerRect.right - padding;

    // Если выбранная сторона не влезает, а противоположная влезает — зеркалим.
    if (position === 'top' && spaceTop < tooltipHeight && spaceBottom > tooltipHeight) {
      newPosition = 'bottom';
    } else if (position === 'bottom' && spaceBottom < tooltipHeight && spaceTop > tooltipHeight) {
      newPosition = 'top';
    } else if (position === 'left' && spaceLeft < tooltipWidth && spaceRight > tooltipWidth) {
      newPosition = 'right';
    } else if (position === 'right' && spaceRight < tooltipWidth && spaceLeft > tooltipWidth) {
      newPosition = 'left';
    }

    setAdjustedPosition(newPosition);

    switch (newPosition) {
      case 'top':
        style = {
          left: triggerRect.left + triggerRect.width / 2,
          top: triggerRect.top - gap,
          transform: 'translate(-50%, -100%)',
        };
        break;
      case 'bottom':
        style = {
          left: triggerRect.left + triggerRect.width / 2,
          top: triggerRect.bottom + gap,
          transform: 'translate(-50%, 0)',
        };
        break;
      case 'left':
        style = {
          left: triggerRect.left - gap,
          top: triggerRect.top + triggerRect.height / 2,
          transform: 'translate(-100%, -50%)',
        };
        break;
      case 'right':
        style = {
          left: triggerRect.right + gap,
          top: triggerRect.top + triggerRect.height / 2,
          transform: 'translate(0, -50%)',
        };
        break;
    }

    // Прижимаем к padding, если координата ушла за левый/верхний край.
    const finalLeft = style.left as number;
    const finalTop = style.top as number;

    if (typeof finalLeft === 'number' && finalLeft < padding) {
      style.left = padding;
    }
    if (typeof finalTop === 'number' && finalTop < padding) {
      style.top = padding;
    }

    setTooltipStyle(style);
  }, [position]);

  useEffect(() => {
    setMounted(true);
  }, []);

  useEffect(() => {
    if (isVisible) {
      calculatePosition();
    }
  }, [isVisible, calculatePosition]);

  // Escape закрывает панель (как blur у триггера).
  useEffect(() => {
    if (!isVisible) return;

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setIsVisible(false);
        triggerRef.current?.blur();
      }
    };

    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [isVisible]);

  // Resize/scroll: пересчёт без зависимости от calculatePosition,
  // чтобы не переподписываться на каждое изменение колбэка.
  useEffect(() => {
    if (!isVisible) return;

    const handleResize = () => {
      if (!tooltipRef.current || !triggerRef.current) return;

      const triggerRect = triggerRef.current.getBoundingClientRect();
      const maxWidth = window.innerWidth - 32;
      const tooltipWidth = Math.min(320, maxWidth);

      let style: React.CSSProperties = {
        maxWidth: `${tooltipWidth}px`,
      };

      switch (position) {
        case 'top':
          style.left = triggerRect.left + triggerRect.width / 2;
          style.top = triggerRect.top - 8;
          style.transform = 'translate(-50%, -100%)';
          break;
        case 'bottom':
          style.left = triggerRect.left + triggerRect.width / 2;
          style.top = triggerRect.bottom + 8;
          style.transform = 'translate(-50%, 0)';
          break;
        case 'left':
          style.left = triggerRect.left - 8;
          style.top = triggerRect.top + triggerRect.height / 2;
          style.transform = 'translate(-100%, -50%)';
          break;
        case 'right':
          style.left = triggerRect.right + 8;
          style.top = triggerRect.top + triggerRect.height / 2;
          style.transform = 'translate(0, -50%)';
          break;
      }

      setTooltipStyle(style);
    };

    handleResize();

    window.addEventListener('resize', handleResize);
    window.addEventListener('scroll', handleResize, true);

    return () => {
      window.removeEventListener('resize', handleResize);
      window.removeEventListener('scroll', handleResize, true);
    };
  }, [isVisible, position]);

  // Клик вне панели и триггера — закрыть.
  useEffect(() => {
    const handleClickOutside = (event: MouseEvent) => {
      if (
        tooltipRef.current &&
        !tooltipRef.current.contains(event.target as Node) &&
        !triggerRef.current?.contains(event.target as Node)
      ) {
        setIsVisible(false);
      }
    };

    if (isVisible) {
      document.addEventListener('mousedown', handleClickOutside);
      return () => document.removeEventListener('mousedown', handleClickOutside);
    }
  }, [isVisible]);

  /**
   * Ступени размера триггера. Глиф остаётся inline с меткой, а кнопка —
   * 32px на десктопе и ≥44px tap-target на мобиле (`iconButtonStyle`).
   */
  const sizeStyles = {
    xs: { width: '20px', minWidth: '20px', height: '20px', minHeight: '20px', fontSize: 'var(--text-xs)' },
    sm: { width: '24px', minWidth: '24px', height: '24px', minHeight: '24px', fontSize: 'var(--text-xs)' },
    md: { width: '28px', minWidth: '28px', height: '28px', minHeight: '28px', fontSize: 'var(--text-sm)' },
    lg: { width: '32px', minWidth: '32px', height: '32px', minHeight: '32px', fontSize: 'var(--text-base)' },
  };

  const iconSize = { xs: 12, sm: 14, md: 16, lg: 18 }[size];

  const iconButtonStyle = isMobile
    ? { minWidth: 44, minHeight: 44 }
    : undefined;

  const getArrowStyles = () => {
    const baseStyle = {
      position: 'absolute' as const,
      width: '0',
      height: '0',
    };

    const borderColor = 'var(--color-border)';

    switch (adjustedPosition) {
      case 'top':
        return {
          ...baseStyle,
          bottom: '-6px',
          left: '50%',
          transform: 'translateX(-50%)',
          borderLeft: '6px solid transparent',
          borderRight: '6px solid transparent',
          borderTop: `6px solid ${borderColor}`,
        };
      case 'bottom':
        return {
          ...baseStyle,
          top: '-6px',
          left: '50%',
          transform: 'translateX(-50%)',
          borderLeft: '6px solid transparent',
          borderRight: '6px solid transparent',
          borderBottom: `6px solid ${borderColor}`,
        };
      case 'left':
        return {
          ...baseStyle,
          right: '-9px',
          top: '50%',
          transform: 'translateY(-50%)',
          borderTop: '6px solid transparent',
          borderBottom: '6px solid transparent',
          borderLeft: `6px solid ${borderColor}`,
        };
      case 'right':
        return {
          ...baseStyle,
          left: '-9px',
          top: '50%',
          transform: 'translateY(-50%)',
          borderTop: '6px solid transparent',
          borderBottom: '6px solid transparent',
          borderRight: `6px solid ${borderColor}`,
        };
      default:
        return {};
    }
  };

  const tooltipContent = isVisible && (
    <div
      ref={tooltipRef}
      role="tooltip"
      style={{
        position: 'fixed',
        zIndex: 10000,
        minWidth: '240px',
        maxWidth: '360px',
        padding: 'var(--space-4)',
        background: 'var(--color-bg-elevated)',
        border: '1px solid var(--color-border)',
        borderRadius: 'var(--radius-md)',
        boxShadow: 'var(--shadow-lg)',
        ...tooltipStyle,
        animation: 'tooltipFadeIn 0.2s cubic-bezier(0.4, 0, 0.2, 1)',
      }}
    >
      <div style={getArrowStyles()} aria-hidden="true" />

      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: 'var(--space-2)',
          marginBottom: 'var(--space-2)',
          fontSize: 'var(--text-sm)',
          fontWeight: 500,
          color: 'var(--color-accent-primary)',
        }}
      >
        <svg
          width="14"
          height="14"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2.5"
          aria-hidden="true"
        >
          <circle cx="12" cy="12" r="10" />
          <path d="M12 16v-4" />
          <path d="M12 8h.01" />
        </svg>
        {title}
      </div>

      <div
        style={{
          fontSize: 'var(--text-xs)',
          lineHeight: 'var(--leading-relaxed)',
          color: 'var(--fg-default)',
        }}
      >
        {contentArray.map((item, index) => (
          <div
            key={index}
            style={{
              marginBottom:
                index < contentArray.length - 1 ? 'var(--space-2)' : 0,
            }}
          >
            {item}
          </div>
        ))}
      </div>

      <style>{`
        @keyframes tooltipFadeIn {
          from {
            opacity: 0;
            transform: ${tooltipStyle.transform || 'translate(-50%, -100%)'} translateY(4px);
          }
          to {
            opacity: 1;
            transform: ${tooltipStyle.transform || 'translate(-50%, -100%)'} translateY(0);
          }
        }
      `}</style>
    </div>
  );

  return (
    <span
      style={{
        position: 'relative',
        display: 'inline-flex',
        alignItems: 'center',
        marginLeft: 'var(--space-1)',
        verticalAlign: 'middle',
      }}
    >
      <button
        ref={triggerRef}
        type="button"
        className="btn btn-icon"
        aria-label={title}
        title={title}
        aria-haspopup="true"
        aria-expanded={isVisible}
        onClick={() => {
          calculatePosition();
          setIsVisible(!isVisible);
        }}
        onMouseEnter={() => {
          calculatePosition();
          setIsVisible(true);
          setIsHovered(true);
        }}
        onMouseLeave={() => {
          setIsVisible(false);
          setIsHovered(false);
        }}
        onFocus={() => {
          calculatePosition();
          setIsVisible(true);
        }}
        onBlur={() => {
          setIsVisible(false);
          setIsHovered(false);
        }}
        style={{
          ...sizeStyles[size],
          ...iconButtonStyle,
          padding: 0,
          borderRadius: 'var(--radius-full)',
          background: 'transparent',
          border: 'none',
          color: isHovered
            ? 'var(--color-accent-primary)'
            : 'var(--fg-dim)',
          cursor: 'pointer',
          display: 'inline-flex',
          alignItems: 'center',
          justifyContent: 'center',
          fontWeight: 500,
          lineHeight: 1,
          transition: 'color var(--transition-fast)',
        }}
      >
        <Icon name="help" size={iconSize} />
      </button>

      {mounted && createPortal(tooltipContent, document.body)}
    </span>
  );
}
