// The rounded corners of both pages, for AgentSuite's tools/round-check/web.mjs. Start the scenes first:
//   python3 tests/round_scenes.py      (it prints the command to run)
const base = process.env.ROUND_URL;
const press = async (page) => { await page.click('#find'); await page.waitForSelector('.press'); };
export default {
  playwright: process.env.ROUND_PLAYWRIGHT,
  scenes: ['light', 'dark'].flatMap((mode) => {
    const open = async (page) => { await page.emulateMedia({ colorScheme: mode }); await page.waitForTimeout(300); };
    return [
      { name: `recorder ${mode}`, url: `${base}/`, prepare: open },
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
