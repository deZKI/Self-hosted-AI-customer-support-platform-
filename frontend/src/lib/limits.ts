/**
 * Единый лимит длины сообщения.
 *
 * `backend/api/v1/schemas.py` (`ChatRequest.message`) — 1000; виджет
 * (`MAX_MESSAGE_LENGTH` в BasjooWidget) и консоль держат то же число.
 * Второй литерал в UI дал рассинхрон 2000 vs 422 на сервере.
 * `backend/tests/test_message_length_contract.py` фиксирует согласованность.
 */
export const MAX_MESSAGE_LENGTH = 1000;