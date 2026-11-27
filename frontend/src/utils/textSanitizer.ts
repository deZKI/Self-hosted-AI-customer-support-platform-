/**
 * Преобразует Markdown в обычный текст:
 * убирает разметку, сохраняет переносы и базовую структуру.
 */
export function sanitizePlainText(markdown: string): string {
  if (!markdown) return '';

  return markdown
    // Жирный **text** / __text__
    .replace(/\*\*(.*?)\*\*/g, '$1')
    .replace(/__(.*?)__/g, '$1')
    // Курсив *text* / _text_
    .replace(/(?<!\w)\*(?!\*)(.*?)\*(?!\*)/g, '$1')
    .replace(/(?<!\w)_(?!_)(.*?)_(?!_)/g, '$1')
    // Зачёркнутый ~~text~~
    .replace(/~~(.*?)~~/g, '$1')
    // Инлайн-код `code`
    .replace(/`(.*?)`/g, '$1')
    // Блок кода ```code```
    .replace(/```[\s\S]*?```/g, '')
    // Заголовки # text
    .replace(/^#{1,6}\s+/gm, '')
    // Маркированный список - / *
    .replace(/^[-*]\s+/gm, '• ')
    // Нумерованный список 1.
    .replace(/^\d+\.\s+/gm, '')
    // Ссылка [text](url) — оставляем text
    .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
    // Картинка ![alt](url)
    .replace(/!\[([^\]]*)\]\([^)]+\)/g, '$1')
    // Цитата > text
    .replace(/^>\s+/gm, '')
    // Лишние пробелы
    .replace(/\s{3,}/g, '  ')
    .trim();
}

/**
 * Проверяет, есть ли в тексте заметная Markdown-разметка.
 * Нужна, чтобы решать, вызывать ли sanitizePlainText.
 */
export function hasMarkdownFormatting(text: string): boolean {
  if (!text) return false;
  const markdownPatterns = [
    /\*\*.*\*\*/,  // жирный
    /`.*`/,        // код
    /\[.*\]\(.*\)/ // ссылка
  ];
  return markdownPatterns.some(pattern => pattern.test(text));
}
