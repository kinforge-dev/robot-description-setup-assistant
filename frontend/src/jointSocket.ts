import { failed, parseJointMessage, type LiveState } from "./liveJoints";

export const RETRY_MS = 3000;
/** The app sends ten messages a second, also when ROS is silent. */
export const SILENCE_MS = 5000;

/**
 * Connect to the live joint-state WebSocket, again and again if need be. Calls `onState`
 * with each message, and with the reason when there is no connection. Returns a function
 * that ends it.
 */
export function connectJointStates(
  url: string,
  onState: (state: LiveState) => void,
  WS: typeof WebSocket = WebSocket,
): () => void {
  let ws: WebSocket;
  let timer: ReturnType<typeof setTimeout>;

  const drop = () => {
    clearTimeout(timer);
    ws.onmessage = ws.onclose = ws.onerror = null;
    ws.close();
  };
  const lose = (state: LiveState) => {
    drop();
    onState(state);
    timer = setTimeout(open, RETRY_MS);
  };
  const expectMessage = () => {
    clearTimeout(timer);
    timer = setTimeout(() => lose(failed("the app does not answer")), SILENCE_MS);
  };
  const open = () => {
    let description: string | null = null; // the app sends it only when it changes
    ws = new WS(url);
    ws.onmessage = (event: MessageEvent) => {
      const state = parseJointMessage(event.data);
      if (state.error) return lose(state);
      if (state.description !== undefined) description = state.description;
      onState({ ...state, description });
      expectMessage();
    };
    ws.onclose = ws.onerror = () => lose(failed("no connection to the app"));
    expectMessage();
  };
  open();
  return drop;
}
