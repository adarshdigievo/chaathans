// Explicit, credential-free cloud smoke test. No host paths are mounted in either container.
const assert = require('node:assert/strict');
const { spawn, spawnSync } = require('node:child_process');
const { randomInt, randomUUID } = require('node:crypto');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { once } = require('node:events');
const readline = require('node:readline');

const image = 'chaathans-registry-smoke:local';
const dockerfile = `FROM node:22-bookworm-slim
COPY --from=ghcr.io/astral-sh/uv:0.11.2 /uv /usr/local/bin/uv
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-venv chromium ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/smoke
ENV PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 CHAATHANS_AGENTS_DIR=/opt/smoke CHAATHANS_AGENT_UPDATE_CHECKS=0
COPY *.whl /tmp/wheel/
RUN uv venv --python /usr/bin/python3 /opt/smoke/venv && uv pip install --python /opt/smoke/venv/bin/python /tmp/wheel/*.whl && rm -rf /tmp/wheel
ENV PATH=/opt/smoke/venv/bin:/usr/local/bin:/usr/bin:/bin
RUN npm install --no-audit --no-fund --ignore-scripts --save-exact @playwright/test@PLAYWRIGHT_VERSION @modelcontextprotocol/sdk@MCP_VERSION && npm cache clean --force
COPY smoke.cjs /opt/smoke/smoke.cjs
USER node
ENV HOME=/home/node
CMD ["node","/opt/smoke/smoke.cjs","--inside"]
`;

function run(command, args, options = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, {stdio:'inherit', ...options});
    child.on('error', reject);
    child.on('exit', (code, signal) => code === 0 ? resolve() : reject(new Error(command + ' failed (' + (signal || code) + ')')));
  });
}

async function isolated() {
  const root = path.resolve(__dirname, '../..');
  const scratch = await fs.mkdtemp(path.join(os.tmpdir(), 'chaathans-registry-docker-'));
  const context = path.join(scratch, 'context');
  const dockerConfig = path.join(scratch, 'docker');
  const id = randomUUID().slice(0, 12);
  const network = 'registry-test-' + id;
  const proxy = 'registry-proxy-' + id;
  const test = 'registry-browser-' + id;
  const endpoint = spawnSync('docker', ['context','inspect','--format','{{ (index .Endpoints "docker").Host }}'], {encoding:'utf8'}).stdout?.trim();
  assert.match(endpoint || '', /^(unix:\/\/|npipe:\/\/)/, 'Use a local Docker engine for this test.');
  const dockerArgs = ['--config',dockerConfig,'--host',endpoint];
  const docker = (...args) => run('docker',[...dockerArgs,...args]);
  let createdProxy = false;
  try {
    await fs.mkdir(context);
    await fs.mkdir(dockerConfig, {mode:0o700});
    const web = path.join(root,'src/chaathans/web');
    if (!require('node:fs').existsSync(path.join(web,'index.html')) ||
        !(await fs.readdir(path.join(web,'assets')).catch(() => [])).some(file => /^index-.*\.js$/.test(file))) {
      await run('npm',['run','build','--prefix','ui'],{cwd:root});
    }
    const wheels = path.join(scratch, 'wheels');
    await run('uv',['build','--wheel','--out-dir',wheels],{cwd:root});
    const built = (await fs.readdir(wheels)).filter(file => file.endsWith('.whl'));
    assert.equal(built.length,1);
    await fs.copyFile(path.join(wheels,built[0]),path.join(context,built[0]));
    const version = require(path.join(root,'ui/package-lock.json')).packages['node_modules/@playwright/test'].version;
    const sdk = require(path.join(root,'agents/package-lock.json')).packages['node_modules/@modelcontextprotocol/sdk'].version;
    await fs.writeFile(path.join(context,'Dockerfile'),dockerfile.replace('PLAYWRIGHT_VERSION',version).replace('MCP_VERSION',sdk));
    await fs.copyFile(__filename,path.join(context,'smoke.cjs'));
    assert.equal((await fs.readdir(context)).length,3);
    await docker('build','--tag',image,context);
    // The browser and agent have no route to external networks or the host gateway.
    // The second, dual-network container forwards HTTPS only to the named public services.
    await docker('network','create','--internal','--opt','com.docker.network.bridge.gateway_mode_ipv4=isolated',network);
    const limited = ['--cap-drop=ALL','--security-opt=no-new-privileges','--pids-limit=512'];
    await docker('create','--name',proxy,'--network','bridge',...limited,image,'node','/opt/smoke/smoke.cjs','--proxy');
    createdProxy = true;
    await docker('network','connect','--alias','registry-egress',network,proxy);
    await docker('start',proxy);
    const proxyUrl = 'http://registry-egress:8080';
    await docker('run','--name',test,'--network',network,'--shm-size=256m',...limited,
      '--env','HTTPS_PROXY='+proxyUrl,'--env','HTTP_PROXY='+proxyUrl,'--env','https_proxy='+proxyUrl,
      '--env','http_proxy='+proxyUrl,'--env','NO_PROXY=127.0.0.1,localhost','--env','no_proxy=127.0.0.1,localhost',image);
  } finally {
    for (const args of [...(createdProxy ? [['logs',proxy]] : []),['rm','--force',test,proxy],['network','rm',network]]) {
      spawnSync('docker',[...dockerArgs,...args],{stdio:args[0] === 'logs' ? 'inherit' : 'ignore'});
    }
    await fs.rm(scratch, {recursive:true, force:true});
  }
}

function inside() {
  assert.ok(require('node:fs').existsSync('/.dockerenv') && process.getuid?.() === 1000,
    'The cloud agent must run as the disposable container user.');
  assert.equal(process.env.HOME,'/home/node');
}

function egressProxy() {
  inside();
  const http = require('node:http');
  const net = require('node:net');
  const allowed = new Set(['cdn.agentclientprotocol.com','github.com','release-assets.githubusercontent.com',
    'objects.githubusercontent.com','opencode.ai','api.opencode.ai','models.opencode.ai','models.dev']);
  const server = http.createServer((_req,res) => {res.writeHead(403);res.end();});
  server.on('clientError',(_error,socket) => socket.destroy());
  server.on('connect',(request,socket,head) => {
    socket.on('error',() => socket.destroy());
    const [host,port] = request.url.toLowerCase().split(':');
    if (port !== '443' || !allowed.has(host) || request.url.includes('@')) {
      if (/^[a-z0-9.-]{1,128}$/.test(host)) console.log('Blocked HTTPS destination:',host);
      socket.end('HTTP/1.1 403 Forbidden\r\n\r\n');
      return;
    }
    const remote = net.connect(443,host,() => {
      socket.write('HTTP/1.1 200 Connection established\r\n\r\n');
      if (head.length) remote.write(head);
      socket.pipe(remote);
      remote.pipe(socket);
    });
    remote.on('error',() => socket.destroy());
    socket.on('error',() => remote.destroy());
    socket.on('close',() => remote.destroy());
    remote.on('close',() => socket.destroy());
  });
  server.listen(8080,'0.0.0.0');
}

async function browserTest() {
  inside();
  const { chromium, expect } = require('@playwright/test');
  assert.ok(!process.env.SSH_AUTH_SOCK && !require('node:fs').existsSync('/var/run/docker.sock'));
  assert.ok(!(await fs.readFile('/proc/net/route','utf8')).split('\n').some(line => line.split(/\s+/)[1] === '00000000'),
    'The browser container must have no default network route.');
  const app = spawn('chaathans',['serve','--data-dir','/home/node/workspace'],{stdio:['ignore','pipe','inherit']});
  let browser;
  try {
    const lines = readline.createInterface({input:app.stdout});
    const [line] = await once(lines,'line');
    const url = JSON.parse(line).url;
    lines.close();
    browser = await chromium.launch({executablePath:'/usr/bin/chromium',headless:true});
    const page = await browser.newPage({viewport:{width:1280,height:900}});
    page.setDefaultTimeout(25000);
    await page.goto(url);
    async function settings() {
      await page.getByRole('button',{name:'Settings',exact:true}).click();
      await page.getByRole('navigation',{name:'Settings sections'}).getByRole('button',{name:'Agents'}).click();
    }
    await settings();
    await page.getByRole('button',{name:'Browse ACP registry'}).click();
    const catalog = page.getByRole('dialog',{name:'ACP agent registry'});
    await catalog.getByRole('searchbox',{name:'Search agents'}).fill('OpenCode');
    const receipt = page.waitForResponse(r => r.url().endsWith('/api/acp-registry/opencode/connect'),{timeout:180000});
    await catalog.getByRole('button',{name:'Connect OpenCode',exact:true}).click();
    const installed = await receipt;
    assert.ok(installed.ok(),'Registry installation failed: ' + await installed.text());
    const {version} = await installed.json();
    console.log('Installed official OpenCode',version);
    const entry = page.getByRole('list',{name:'Local coding clients'}).getByRole('listitem').filter({hasText:'OpenCode'});
    await expect(entry).toContainText(/ACP v1/i,{timeout:90000});
    const providers = await page.evaluate(async () => (await fetch('/api/providers')).json());
    const provider = providers.find(item => item.id === 'registry-opencode');
    assert.equal(provider.registry_id,'opencode');
    assert.equal(provider.allowance_supported,false);
    const advertised = await page.evaluate(async () => (await fetch('/api/providers/registry-opencode/options')).json());
    const options = advertised.options?.find(item => item.category === 'model')?.options || [];
    const free = options.flatMap(item => item.options || [item]).filter(item => /^opencode\/.+-free$/.test(item.value));
    assert.ok(free.length,'No free OpenCode-hosted model in ACP choices: ' + JSON.stringify({source:advertised.source,
      detail:advertised.detail, choices:options.length}));
    async function arithmetic(modelId,prompt,answer) {
      await page.getByRole('textbox',{name:'Message',exact:true}).fill(prompt);
      const sent = page.waitForResponse(r => r.request().method() === 'POST' && /\/api\/chats\/[^/]+\/messages$/.test(r.url()));
      await page.getByRole('button',{name:'Send message',exact:true}).click();
      const response = await sent;
      assert.ok(response.ok(),'Could not send message: HTTP '+response.status());
      const {run} = await response.json();
      let current;
      await expect.poll(async () => {
        current = await page.evaluate(async id => (await fetch('/api/runs/'+id)).json(),run.id);
        return current.status;
      },{timeout:180000,intervals:[500,1000,2000]}).toMatch(/^(completed|failed|blocked|cancelled|waiting)$/);
      assert.equal(current.provider,'registry-opencode');
      assert.equal(current.model,modelId);
      if (current.status === 'failed' && /upstream request failed: model is unavailable/i.test(current.summary)) {
        console.warn('Upstream model unavailable:',modelId);
        return null;
      }
      assert.equal(current.status,'completed',String(current.summary).slice(0,160));
      assert.equal(current.summary.match(/\b\d+\b/g)?.at(-1),String(answer),'Incorrect arithmetic answer');
      await expect(page.getByText(current.summary,{exact:true}).last()).toBeVisible();
      return current;
    }
    const a = randomInt(100,500), b = randomInt(100,500), sum = a+b;
    // The public catalog can lag a retirement. Only retry an explicit
    // availability failure, and never switch models during a conversation.
    let first, modelId;
    for (const chosen of free.slice(0,3)) {
      modelId = chosen.value;
      await page.getByRole('button',{name:/^New chat/}).first().click();
      await page.getByRole('button',{name:/^Coding agent:/}).click();
      const picker = page.getByRole('dialog',{name:'Choose agent and model'});
      await picker.getByRole('button',{name:'OpenCode',exact:true}).click();
      await picker.locator('.model-results button').filter({hasText:chosen.name}).first().click({timeout:45000});
      await picker.getByRole('button',{name:'Use selection'}).click();
      console.log('Selected',modelId);
      first = await arithmetic(modelId,'Calculate '+a+' + '+b+' mentally. Reply with digits only.',sum);
      if (first) break;
    }
    assert.ok(first,'The sampled free OpenCode models were unavailable.');
    const second = await arithmetic(modelId,'Multiply your preceding answer by 3. Reply with digits only.',sum*3);
    assert.ok(second,'OpenCode model became unavailable during the continuation check.');
    assert.equal(second.chat_id,first.chat_id);
    assert.ok(first.session_id && second.session_id === first.session_id);
    await settings();
    await entry.getByRole('button',{name:'Disconnect',exact:true}).click();
    await expect(entry).toHaveCount(0,{timeout:20000});
    console.log(JSON.stringify({agent:'OpenCode',version,model:modelId,completedTurns:2,
      arithmetic:[a,b,sum,sum*3],nativeContinuation:second.continuation,accountQuotaRequired:false,disconnected:true}));
  } finally {
    if (browser) await browser.close();
    app.kill('SIGTERM');
  }
}

const mode = process.argv[2];
if (mode === '--proxy') egressProxy();
else (mode === '--inside' ? browserTest() : isolated()).catch(error => { console.error(error.message); process.exitCode=1; });
