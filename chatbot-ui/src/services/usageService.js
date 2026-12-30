/**
 * Records each conversation for the usage dashboard (/cb/dashboard).
 */
// const USAGE_URL = 'https://devapi.flex-work.in/cb/api/usage/session'; // DEV
const USAGE_URL = 'https://api.flex-work.in/cb/api/usage/session'; // PROD

let lastBody = '';
let queue = Promise.resolve();

export const trackConversation = (sessionId, userSelections) => {
  // Free chat questions are not part of the report, so they are not sent
  const { contactInfo, userInfo, open_chat, ...selections } = userSelections;
  const body = JSON.stringify({
    sessionId,
    name: contactInfo.name,
    email: contactInfo.email,
    phone: contactInfo.phone,
    selections
  });
  if (body === lastBody) return;
  lastBody = body;

  // One at a time, so an older snapshot can never overwrite a newer one.
  // Tracking problems must not interrupt the chat.
  queue = queue
    .then(() => fetch(USAGE_URL, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body,
      keepalive: true
    }))
    .catch(() => {});
};
