// Trusted OpenCode hook, outside the customer source snapshot. It states the
// round limit and permits no model request beyond it. The note is identical on
// every round but the last, so the provider can reuse its cached prompt prefix.
// When exploration ends without a review, the harness writes one from the
// saved evidence (writing.py); this hook never changes a request's content.
// OpenCode treats every export as a plugin entry point. Keep constants private.
const STOP = 'Review round limit reached without a final answer; no further model request permitted';

export default async function limitRounds(_input, options = {}) {
  const maxRounds = options.maxRounds;
  if (!Number.isInteger(maxRounds) || maxRounds < 1) {
    throw new Error('Round limit must be a positive integer');
  }
  const sessions = new Map();
  return {
    'experimental.chat.system.transform': async ({ sessionID }, output) => {
      if (!sessionID) throw new Error('Round limit requires a session ID');
      const round = (sessions.get(sessionID) || 0) + 1;
      if (round > maxRounds) throw new Error(STOP);
      sessions.set(sessionID, round);
      output.system.push(round === maxRounds
        ? `This is the last of ${maxRounds} rounds. Return the review JSON now ` +
          'from the evidence already gathered. List unexamined areas in limitations.'
        : `This review has at most ${maxRounds} rounds. Read the diff first, then changed code and ` +
          'directly relevant callers/tests. Avoid repeated searches. Finish early when the ' +
          'actionable evidence is sufficient.');
    },
    'chat.params': async ({ sessionID }, output) => {
      if (!sessions.has(sessionID)) throw new Error('Missing review round state');
      if (options.outputTokens !== undefined) output.maxOutputTokens = options.outputTokens;
    },
  };
}
