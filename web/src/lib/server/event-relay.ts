import "server-only";

/** Up to 18 digits (what the API accepts); anything else means "from the start". */
export function parseLastEventId(value: string | null): number | undefined {
  if (!value || !/^\d{1,18}$/.test(value)) return undefined;
  return Number(value);
}

/** A relay stream is long-lived but bounded (the API closes it after its max duration anyway). */
export const MAX_RELAY_BYTES = 32 * 1024 * 1024;

/** Pass bytes through unchanged (no re-framing, no buffering) and stop at the byte cap. */
export function capStream(
  source: ReadableStream<Uint8Array>,
  maxBytes = MAX_RELAY_BYTES,
  onEnd: () => void = () => {},
): ReadableStream<Uint8Array> {
  let sent = 0;
  const reader = source.getReader();
  return new ReadableStream<Uint8Array>({
    async pull(controller) {
      try {
        const { done, value } = await reader.read();
        if (done) {
          onEnd();
          controller.close();
          return;
        }
        sent += value.byteLength;
        if (sent > maxBytes) {
          await reader.cancel();
          onEnd();
          controller.close(); // EventSource reconnects with Last-Event-ID
          return;
        }
        controller.enqueue(value);
      } catch {
        onEnd();
        controller.close(); // upstream went away or shutdown: end cleanly, the browser reconnects
      }
    },
    async cancel(reason) {
      onEnd();
      await reader.cancel(reason); // browser disconnected: release the upstream stream
    },
  });
}
