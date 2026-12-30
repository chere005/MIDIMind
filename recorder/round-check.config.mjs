// The rounded corners of both pages, for AgentSuite's tools/round-check/web.mjs. Start the scenes first:
//   python3 tests/round_scenes.py      (it prints the command to run)
const base = process.env.ROUND_URL;
const press = async (page) => { await page.click('#find'); await page.waitForSelector('.press'); };
// Two takes that could not be sent, one with a long name and one on its way.
const waiting = (page) => page.evaluate(() => {
  const take = (id, name, more) => list({ id, disk: Promise.resolve(), events: [], clock: {}, kept: true, blob: new Blob([new Uint8Array(3000000)], { type: 'video/webm' }),
    meta: { project: 'demo', name, started: '2026-01-02T03:04:05Z', seconds: 72, inputs: {} }, ...more });
  take('a', 'a long name for a take that goes on and on', { problem: 'the recorder could not be reached', why: 'The camera stopped, so the recording stopped at 1:12.' });
  take('b', '', { sending: true });
  document.querySelector('#unsent li:last-child .bar i').style.width = '40%';
});
export default {
  playwright: process.env.ROUND_PLAYWRIGHT,
  scenes: ['light', 'dark'].flatMap((mode) => {
    const open = async (page) => { await page.emulateMedia({ colorScheme: mode }); await page.waitForTimeout(300); };
    return [
      { name: `recorder ${mode}`, url: `${base}/`, prepare: open },
      { name: `recorder unsent ${mode}`, url: `${base}/`, prepare: async (page) => { await open(page); if (!await page.locator('#unsent li').count()) await waiting(page); }, steps: [
        async (page) => { await page.focus('#unsent .again'); await page.keyboard.press('Tab'); },
      ] },
      { name: `studio empty ${mode}`, url: `${base}/studio#empty`, prepare: open },
      { name: `studio done ${mode}`, url: `${base}/studio#done`, prepare: open, steps: [
        async (page) => { await page.uncheck('#follow'); await page.focus('#go'); },
        async (page) => { await page.focus('#add'); await page.keyboard.press('Tab'); },
        async (page) => { await page.click('.press .picture'); await page.waitForTimeout(300); },
      ] },
      { name: `studio new ${mode}`, url: `${base}/studio#new`, prepare: async (page) => { await open(page); if (!await page.locator('.press').count()) await press(page); } },
    ];
  }),
};
