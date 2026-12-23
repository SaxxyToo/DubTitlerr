import { expect, test, type Page } from '@playwright/test';
import { API_KEY, expectNoAxeViolations, reset, signIn } from './helpers';

async function openGlossary(page: Page) {
  await page.goto('/review#/glossary');
  await signIn(page);
  await expect(page.getByRole('region', { name: 'Glossary editor' })).toBeVisible();
  await expect(page.getByLabel('Name to add')).toBeVisible();
}
const entriesOf = (page: Page) => page.getByRole('region', { name: 'Entries' });

test('a refused save says why in plain words and keeps the typed name', async ({ page }) => {
  await openGlossary(page);
  const cases: Array<[number, object, RegExp]> = [
    [409, { error: 'version conflict', version: 'abc' }, /conflict/i],
    [503, { error: 'glossary busy' }, /Glossary busy; try again\./],
    [400, { error: 'already there' }, /Invalid request: already there/],
    [404, { error: 'no such glossary' }, /Unknown show: no such glossary/],
  ];
  await page.getByLabel('Name to add').fill('Nami');
  for (const [status, json, expected] of cases) {
    await page.route('**/api/glossary/draft', (route) =>
      route.request().method() === 'POST' ? route.fulfill({ status, json }) : route.continue(),
    );
    await page.getByRole('button', { name: 'Add', exact: true }).click();
    await expect(page.getByRole('alert')).toContainText(expected);
    await expect(page.locator('.notice.success')).toHaveCount(0);
    await expect(page.getByLabel('Name to add')).toHaveValue('Nami');
    await page.unroute('**/api/glossary/draft');
  }
});

test('leaving the glossary with unsaved text asks first; declining stays put', async ({ page }) => {
  await openGlossary(page);
  await page.getByLabel('Name to add').fill('Half typed');
  const toDashboard = async () => {
    // On a phone the drawer closes after every choice, so open it again before each click.
    if (await page.getByRole('button', { name: 'Toggle navigation' }).isVisible())
      await page.getByRole('button', { name: 'Toggle navigation' }).click();
    await page
      .getByRole('navigation', { name: 'Primary navigation' })
      .getByRole('button', { name: 'Dashboard' })
      .click();
  };
  const messages: string[] = [];
  page.once('dialog', (d) => {
    messages.push(d.message());
    void d.dismiss();
  });
  await toDashboard();
  await expect.poll(() => messages.length).toBe(1);
  expect(messages[0]).toMatch(/glossary/i);
  expect(new URL(page.url()).hash).toBe('#/glossary');
  await expect(page.getByLabel('Name to add')).toHaveValue('Half typed');

  page.once('dialog', (d) => void d.accept());
  await toDashboard();
  await expect(page.getByRole('heading', { name: 'Pipeline status' })).toBeVisible();
  expect(new URL(page.url()).hash).toBe('#/dashboard');
});

test('an untouched glossary never asks before leaving', async ({ page }) => {
  await openGlossary(page);
  let asked = false;
  page.on('dialog', (d) => {
    asked = true;
    void d.dismiss();
  });
  if (await page.getByRole('button', { name: 'Toggle navigation' }).isVisible())
    await page.getByRole('button', { name: 'Toggle navigation' }).click();
  await page
    .getByRole('navigation', { name: 'Primary navigation' })
    .getByRole('button', { name: 'Dashboard' })
    .click();
  await expect(page.getByRole('heading', { name: 'Pipeline status' })).toBeVisible();
  expect(asked).toBe(false);
});

// --- against the real server ---------------------------------------------------------------------------

test.describe('entries on the fixture server', () => {
  test.beforeEach(async ({ request }) => reset(request));

  test('an added name, an answer and a correction are all still there after a reload', async ({ page }) => {
    await openGlossary(page);
    await expect(page.getByLabel('Show', { exact: true }).locator('option')).toHaveText([
      'Neon Harbor',
      'Paper Moon',
    ]);
    const view = entriesOf(page);
    await view.getByLabel('Name to add').fill('Tolly Marsh');
    await view.getByLabel('What it is').selectOption('place');
    await view.getByRole('button', { name: 'Add', exact: true }).click();
    await expect(view.getByText('Places (1)')).toBeVisible();
    await view.getByRole('group', { name: 'Kestrel' }).getByRole('button', { name: 'Keep' }).click();
    await expect(view.getByText('1 not answered', { exact: false })).toBeVisible();
    await expect(view.getByRole('button', { name: 'Correct' })).toBeDisabled();
    await view.getByLabel('Heard as').fill('Tolly March');
    await view.getByLabel('Should be').fill('Tolly Marsh');
    await view.getByRole('button', { name: 'Correct' }).click();
    await expect(view.getByRole('heading', { name: 'Your corrections (1)' })).toBeVisible();
    await expect(view.getByLabel('Heard as')).toHaveValue('');

    await page.reload();
    await expect(view.getByText('Places (1)')).toBeVisible();
    await expect(view.getByText('1 not answered', { exact: false })).toBeVisible();
    await view.getByRole('button', { name: 'Remove Tolly March to Tolly Marsh' }).click();
    await expect(view.getByRole('heading', { name: 'Your corrections (0)' })).toBeVisible();

    await page.getByLabel('Show', { exact: true }).selectOption('Paper Moon'); // each show has its own answers
    await expect(view.getByText('2 not answered', { exact: false })).toBeVisible();
    await expect(view.getByText('Places (1)')).toHaveCount(0);
  });

  test('has no accessibility violations', async ({ page }) => {
    await openGlossary(page);
    await expectNoAxeViolations(page);
  });
});

test('a show with nothing built yet says when it will be', async ({ page }) => {
  await page.route(/\/api\/glossary\/draft/, (route) => route.fulfill({ json: { draft: false } }));
  await page.goto('/review#/glossary');
  await signIn(page);
  await expect(page.getByText('This show has no entries yet', { exact: false })).toBeVisible();
});

test('an admin tests and saves the wiki override, and the page shows the saved value', async ({ page }) => {
  let wiki = '';
  let posted: Record<string, unknown> | null = null;
  const detail = () => ({ show: 'Neon Harbor', version: 'v1', wiki });
  await page.route(/\/api\/glossary\?show=/, (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(detail()) }),
  );
  await page.route('**/api/glossary/wiki-test', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        api: 'https://yugioh.fandom.com/api.php',
        sitename: 'Yu-Gi-Oh! Wiki',
      }),
    }),
  );
  await page.route('**/api/glossary', async (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    posted = route.request().postDataJSON();
    wiki = String(posted?.wiki ?? '');
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, version: 'v2' }),
    });
  });
  await openGlossary(page);
  const field = page.getByLabel('Wiki', { exact: true });
  await expect(field).toHaveValue('');
  await expect(
    page.getByText('Fandom or MediaWiki site URL, e.g. https://yugioh.fandom.com. Empty = auto-detect.'),
  ).toBeVisible();
  await field.fill('https://yugioh.fandom.com');
  await page.getByRole('button', { name: 'Test wiki' }).click();
  await expect(page.getByText('Yu-Gi-Oh! Wiki')).toBeVisible();
  await page.getByLabel('Name to add').fill('Half typed');
  await page.getByRole('button', { name: 'Save wiki' }).click();
  await expect(page.locator('.notice.success').first()).toBeVisible();
  expect(posted).toEqual({ show: 'Neon Harbor', expected_version: 'v1', wiki: 'https://yugioh.fandom.com' });
  await expect(field).toHaveValue('https://yugioh.fandom.com');
  await expect(page.getByLabel('Name to add')).toHaveValue('Half typed'); // a wiki save keeps the term form
});

test('an admin finds wikis, sees the wrong one in use, and switches', async ({ page }) => {
  let wiki = 'https://harbor.fandom.com';
  const posted: Record<string, unknown>[] = [];
  const row = (sub: string, sitename: string, articles: number, match: string, linked = false) => ({
    api: `https://${sub}.fandom.com/api.php`,
    site: `https://${sub}.fandom.com/wiki/Main_Page`,
    sitename,
    articles,
    match,
    linked,
  });
  await page.route(/\/api\/glossary\?show=/, (route) => {
    const show = new URL(route.request().url()).searchParams.get('show');
    return route.fulfill({ json: { show, version: 'v1', wiki } });
  });
  await page.route('**/api/glossary/wiki-find', (route) =>
    route.fulfill({
      json: {
        ok: true,
        show: route.request().postDataJSON().show,
        saved: true,
        in_use: 'https://harbor.fandom.com/api.php',
        unreachable: null,
        candidates: [
          row('harbor', 'Boats Wiki', 4418, ''),
          row('neonharbor', 'Neon Harbor Wiki', 229, 'exact', true),
        ],
      },
    }),
  );
  await page.route('**/api/glossary', async (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    posted.push(route.request().postDataJSON());
    wiki = String(posted[0].wiki);
    await route.fulfill({ json: { ok: true, version: 'v2' } });
  });
  await openGlossary(page);
  await page.getByRole('button', { name: 'Find wikis' }).click();
  const list = page.getByRole('region', { name: 'Wikis found' });
  const wrong = list.getByRole('listitem').filter({ hasText: 'Boats Wiki' });
  await expect(wrong).toContainText('In use (saved)');
  await expect(wrong).toContainText('does not match the show');
  const right = list.getByRole('listitem').filter({ hasText: 'Neon Harbor Wiki' });
  await expect(right).toContainText('229 articles. Listed for this show on Wikidata.');
  await expect(right.getByRole('link')).toHaveAttribute(
    'href',
    'https://neonharbor.fandom.com/wiki/Main_Page',
  );
  await right.getByRole('button', { name: 'Use Neon Harbor Wiki' }).click();
  await expect(right).toContainText('In use (saved)');
  await expect(wrong.getByRole('button', { name: 'Use Boats Wiki' })).toBeVisible();
  expect(posted).toEqual([
    { show: 'Neon Harbor', expected_version: 'v1', wiki: 'https://neonharbor.fandom.com' },
  ]);
  await expect(page.getByLabel('Wiki', { exact: true })).toHaveValue('https://neonharbor.fandom.com');
  await page.getByLabel('Show', { exact: true }).selectOption('Paper Moon'); // another show must not inherit the list
  await expect(list).toHaveCount(0);
});

test('a non-admin sees the wiki as text with no Test or Save', async ({ page, request }) => {
  await reset(request);
  const made = await request.post('/api/users', {
    headers: { 'X-Api-Key': API_KEY },
    data: { username: 'viewer', password: 'viewer password!', role: 'user' },
  });
  expect([201, 409]).toContain(made.status());
  await page.goto('/review#/glossary');
  await signIn(page, 'viewer', 'viewer password!');
  await expect(page.getByLabel('Name to add')).toBeVisible();
  await expect(page.getByText('Wiki', { exact: true })).toBeVisible();
  await expect(page.getByRole('textbox', { name: 'Wiki', exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Test wiki' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Save wiki' })).toHaveCount(0);
});

test.describe('unanchored repair', () => {
  test('offers the per-show switch and sends it', async ({ page }) => {
    await openGlossary(page);
    const banner = page
      .locator('.notice.info-notice')
      .filter({ hasText: 'no English subtitle to anchor repair' });
    await expect(banner).toBeVisible();
    await expect(banner).toContainText('1 episode has');

    let body: Record<string, unknown> | null = null;
    await page.route('**/api/glossary', async (route) => {
      if (route.request().method() !== 'POST') return route.continue();
      body = route.request().postDataJSON() as Record<string, unknown>;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ ok: true, version: 'v2' }),
      });
    });

    await banner.getByRole('button', { name: 'Enable unanchored repair' }).click();
    await expect(page.locator('.notice.success').first()).toContainText('Unanchored repair is on');
    expect(body).toMatchObject({ unanchored_repair: true, show: 'Neon Harbor' });
  });

  test('the banner has no accessibility violations', async ({ page }) => {
    await openGlossary(page);
    await expect(page.locator('.notice.info-notice')).toBeVisible();
    await expectNoAxeViolations(page);
  });
});

test.describe('the entries built from the wiki', () => {
  const row = (heard: string, means: string, times: number) => ({ heard, means, times, confirmed: 2 });
  const entries = [
    {
      name: 'Misa Amara',
      kind: 'character',
      wiki_page: 'Misa Amara',
      used: 454,
      episodes: 26,
      short_names: ['Misa'],
      also_called: ['Second Vessa'],
      misheard_as: [row('Nisa', 'Misa', 2), row('Meesa', 'Misa', 9)],
    },
    { name: 'Tessaly', kind: 'place', wiki_page: 'Port Tessaly', used: 1, episodes: 1 },
    { name: 'Gehhen', kind: 'undecided', used: 7, episodes: 2 },
  ];

  async function withDraft(page: Page, extra: object = {}) {
    const decisions: Record<string, string> = {};
    const posted: Record<string, unknown>[] = [];
    const answer = () => ({
      draft: true,
      show: 'Neon Harbor',
      version: `v${posted.length}`,
      wiki: 'https://neon.fandom.com/api.php',
      episodes: 26,
      entries,
      decisions,
      corrections: {},
      left: {
        names: decisions.gehhen ? 0 : 1,
        misheard: ['nisa > misa', 'meesa > misa'].filter((k) => !decisions[k]).length,
      },
      ...extra,
    });
    await page.route(/\/api\/glossary\/draft/, (route) => {
      if (route.request().method() === 'POST') {
        const body = route.request().postDataJSON();
        posted.push(body);
        for (const key of body.decide ?? []) {
          if (body.keep === null) delete decisions[key];
          else decisions[key] = body.keep ? 'keep' : 'drop';
        }
      }
      return route.fulfill({ json: answer() });
    });
    await openGlossary(page);
    return posted;
  }

  test('shows what each entry is, and takes the answers', async ({ page }) => {
    const posted = await withDraft(page);
    const view = entriesOf(page);
    const misa = view.getByRole('listitem').filter({ has: page.getByRole('link', { name: 'Misa Amara' }) });
    await expect(misa).toContainText('Misa, Second Vessa');
    await expect(misa).toContainText('454 times in 26 episodes');
    await expect(misa.getByRole('link')).toHaveAttribute('href', 'https://neon.fandom.com/wiki/Misa_Amara');

    const word = view.getByRole('group', { name: 'Gehhen' });
    await word.getByRole('button', { name: 'Keep' }).click();
    await expect(word.getByRole('button', { name: 'Keep' })).toHaveAttribute('aria-pressed', 'true');
    await view.getByRole('group', { name: 'Nisa to Misa' }).getByRole('button', { name: 'Drop' }).click();
    await expect(view.getByText('1 not answered', { exact: false })).toBeVisible();
    await word.getByRole('button', { name: 'Keep' }).click(); // pressing an answer again takes it back
    await expect(word.getByRole('button', { name: 'Keep' })).toHaveAttribute('aria-pressed', 'false');
    await view.getByRole('button', { name: 'Drop Misa Amara' }).click();
    await expect(view.getByRole('button', { name: 'Put back Misa Amara' })).toBeVisible();
    expect(posted.map((p) => [p.decide, p.keep, p.expected_version])).toEqual([
      [['gehhen'], true, 'v0'],
      [['nisa > misa'], false, 'v1'],
      [['gehhen'], null, 'v2'],
      [['misa amara'], false, 'v3'],
    ]);
  });

  test('says what a show without a wiki was built from, and links nowhere', async ({ page }) => {
    await withDraft(page, { wiki: null });
    const view = entriesOf(page);
    await expect(
      view.getByText("Built from AniList's cast (no wiki was found)", { exact: false }),
    ).toBeVisible();
    await expect(view.getByRole('heading', { name: 'Names to check (1)' })).toBeVisible();
    await expect(view.getByText('Misa Amara')).toBeVisible();
    await expect(view.getByRole('link')).toHaveCount(0);
  });

  test('keeps the remaining mishearings at once, and filters', async ({ page }) => {
    const posted = await withDraft(page);
    const view = entriesOf(page);
    await view.getByRole('button', { name: 'Keep the other 2' }).click();
    await expect(view.getByRole('button', { name: /Keep the other/ })).toHaveCount(0);
    expect(posted[0].decide).toEqual(['meesa > misa', 'nisa > misa']);
    await view.getByLabel('Filter the entries').fill('tess');
    await expect(view.getByRole('link', { name: 'Tessaly' })).toBeVisible();
    await expect(view.getByRole('link', { name: 'Misa Amara' })).toHaveCount(0);
  });

  test('adds a name by hand', async ({ page }) => {
    const posted = await withDraft(page);
    const view = entriesOf(page);
    await expect(view.getByRole('button', { name: 'Add', exact: true })).toBeDisabled();
    await view.getByLabel('Name to add').fill('  Tolly Marsh ');
    await view.getByLabel('What it is').selectOption('place');
    await view.getByRole('button', { name: 'Add', exact: true }).click();
    await expect(view.getByLabel('Name to add')).toHaveValue('');
    expect(posted[0]).toMatchObject({ add: 'Tolly Marsh', kind: 'place', expected_version: 'v0' });
  });

  test('says when the wiki is probably the wrong one', async ({ page }) => {
    await withDraft(page, { better_wiki: 'https://neonharbor.fandom.com/api.php' });
    await expect(page.getByRole('alert')).toContainText('A better match is https://neonharbor.fandom.com.');
  });

  test('fits the screen and has no accessibility violations', async ({ page }) => {
    await withDraft(page);
    const sideways = () => document.documentElement.scrollWidth - document.documentElement.clientWidth;
    expect(await page.evaluate(sideways)).toBe(0);
    await expectNoAxeViolations(page);
  });
});
