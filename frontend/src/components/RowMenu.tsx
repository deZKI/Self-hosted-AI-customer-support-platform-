import {
	CSSProperties,
	ReactNode,
	useCallback,
	useEffect,
	useLayoutEffect,
	useRef,
	useState,
} from "react";
import { createPortal } from "react-dom";
import { Icon } from "./Icon";

/**
 * Overflow-меню строки списка.
 *
 * Строки внутри `.list` / `.list-frame` с `overflow: hidden`, чтобы разделители
 * не вылезали за скругление. Абсолютное меню в строке обрезается: в браузере
 * меню 200×150 при y=500 у `ul.list`, заканчивающегося на y=508, видно ~8px —
 * на десктопе тоже незаметно для последней строки.
 *
 * Панель в портале на `document.body` с `position: fixed` по rect триггера —
 * вне контекста обрезки, clip на списке сохраняем. Не «чинить» снятием
 * не снимать `overflow: hidden`.
 */

/** Distance between the trigger and панель (== var(--space-1)). */
const MENU_GAP = 4;

export interface MenuRect {
	top: number;
	bottom: number;
	left: number;
	right: number;
}

export interface MenuSize {
	width: number;
	height: number;
}

export interface MenuPosition {
	top: number;
	left: number;
}

function clamp(value: number, max: number): number {
	return Math.min(Math.max(value, 0), Math.max(max, 0));
}

/**
 * Позиция `position: fixed` меню с прижатием к viewport.
 *
 * По вертикали: ниже триггера; выше, если снизу не влезает и сверху есть место;
 * затем clamp в viewport. По горизонтали: `end` — по правому краю триггера,
 * `start` — по левому, с clamp.
 *
 * Экспорт для тестов: в jsdom нет layout — измеряемая половина контракта,
 * портал — вторая.
 */
export function computeMenuPosition(
	trigger: MenuRect,
	menu: MenuSize,
	viewport: MenuSize,
	align: "start" | "end",
): MenuPosition {
	let top = trigger.bottom + MENU_GAP;
	const above = trigger.top - menu.height - MENU_GAP;
	if (top + menu.height > viewport.height && above >= 0) {
		top = above;
	}
	top = clamp(top, viewport.height - menu.height);

	let left = align === "end" ? trigger.right - menu.width : trigger.left;
	left = clamp(left, viewport.width - menu.width);

	return { top, left };
}

/**
 * Страховка клика по строке: попадание в контрол (триггер меню, ссылка, пункт)
 * обрабатывается только им и не должно дублировать навигацию строки.
 */
export function isRowControl(target: EventTarget | null): boolean {
	if (!(target instanceof Element)) return false;
	return Boolean(
		target.closest("button, a, [role='menu'], [role='menuitem']"),
	);
}

export interface RowMenuProps {
	/** Имя меню для a11y. */
	label: string;
	/** Имя кнопки-триггера для a11y. */
	triggerLabel: string;
	open: boolean;
	onOpenChange: (open: boolean) => void;
	/** `end` (default) right-aligns панель to the trigger. */
	align?: "start" | "end";
	triggerTestId?: string;
	menuTestId?: string;
	/** Inline-стили триггера, напр. touch target 44px на мобилке. */
	triggerStyle?: CSSProperties;
	children: ReactNode;
}

export default function RowMenu({
	label,
	triggerLabel,
	open,
	onOpenChange,
	align = "end",
	triggerTestId,
	menuTestId,
	triggerStyle,
	children,
}: RowMenuProps) {
	const triggerRef = useRef<HTMLButtonElement | null>(null);
	const menuRef = useRef<HTMLDivElement | null>(null);
	const [position, setPosition] = useState<MenuPosition | null>(null);

	// Слушатели не переподписываем на каждый рендер из‑за inline-колбэка — ref
	// хранит актуальный обработчик.
	const onOpenChangeRef = useRef(onOpenChange);
	onOpenChangeRef.current = onOpenChange;

	const updatePosition = useCallback(() => {
		const trigger = triggerRef.current;
		const menu = menuRef.current;
		if (!trigger || !menu) return;
		const triggerRect = trigger.getBoundingClientRect();
		const menuRect = menu.getBoundingClientRect();
		setPosition(
			computeMenuPosition(
				{
					top: triggerRect.top,
					bottom: triggerRect.bottom,
					left: triggerRect.left,
					right: triggerRect.right,
				},
				{
					width: menuRect.width || menu.offsetWidth,
					height: menuRect.height || menu.offsetHeight,
				},
				{ width: window.innerWidth, height: window.innerHeight },
				align,
			),
		);
	}, [align]);

	// Считаем позицию после mount панели (размер известен только в DOM) и при
	// scroll/resize: `position: fixed` не едет за триггером.
	useLayoutEffect(() => {
		if (!open) {
			setPosition(null);
			return;
		}
		updatePosition();
		window.addEventListener("resize", updatePosition);
		window.addEventListener("scroll", updatePosition, true);
		return () => {
			window.removeEventListener("resize", updatePosition);
			window.removeEventListener("scroll", updatePosition, true);
		};
	}, [open, updatePosition]);

	useEffect(() => {
		if (!open) return;
		const close = () => onOpenChangeRef.current(false);
		const handleMouseDown = (event: MouseEvent) => {
			const target = event.target as Node | null;
			if (!target) return;
			if (menuRef.current?.contains(target)) return;
			// Триггер сам переключает меню — закрытие здесь откроет его в том же клике.
			if (triggerRef.current?.contains(target)) return;
			close();
		};
		const handleKeyDown = (event: KeyboardEvent) => {
			if (event.key !== "Escape") return;
			event.preventDefault();
			close();
			triggerRef.current?.focus();
		};
		document.addEventListener("mousedown", handleMouseDown);
		document.addEventListener("keydown", handleKeyDown);
		window.addEventListener("blur", close);
		return () => {
			document.removeEventListener("mousedown", handleMouseDown);
			document.removeEventListener("keydown", handleKeyDown);
			window.removeEventListener("blur", close);
		};
	}, [open]);

	return (
		<>
			<button
				type="button"
				ref={triggerRef}
				className="btn btn-icon"
				data-testid={triggerTestId}
				aria-label={triggerLabel}
				title={triggerLabel}
				aria-haspopup="menu"
				aria-expanded={open}
				style={triggerStyle}
				onClick={() => onOpenChange(!open)}
			>
				<Icon name="more" size={16} />
			</button>
			{open &&
				createPortal(
					<div
						ref={menuRef}
						role="menu"
						className="row-menu"
						data-testid={menuTestId}
						aria-label={label}
						style={{
							top: position ? position.top : 0,
							left: position ? position.left : 0,
							// До первого измерения — скрыто и вне a11y-дерева.
							visibility: position ? "visible" : "hidden",
						}}
						onClick={(event) => {
							const target = event.target as HTMLElement;
							if (!target.closest("[role='menuitem']")) return;
							onOpenChange(false);
							triggerRef.current?.focus();
						}}
					>
						{children}
					</div>,
					document.body,
				)}
		</>
	);
}
