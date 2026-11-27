const fs = require('fs');
const path = require('path');
const vm = require('vm');

const code = fs.readFileSync(path.join(__dirname, 'xh_crypto.js'), 'utf8');
const sandbox = {
  console,
  atob: (s) => Buffer.from(s, 'base64').toString('binary'),
  btoa: (s) => Buffer.from(s, 'binary').toString('base64'),
  TextDecoder, TextEncoder,
  crypto: require('crypto').webcrypto,
  navigator: { userAgent: 'MicroMessenger' },
  location: { href: 'https://xinhua.51tingyi.com/' },
  document: {
    addEventListener() {},
    createElement() { return { style: {}, appendChild() {}, setAttribute() {} }; },
    body: { appendChild() {} },
    documentElement: { style: {} },
    getElementsByTagName() { return []; },
    cookie: '',
  },
};
sandbox.window = sandbox;
sandbox.self = sandbox;
sandbox.globalThis = sandbox;
sandbox.top = sandbox;
vm.createContext(sandbox);
vm.runInContext(code, sandbox);

let input = '';
process.stdin.on('data', (d) => { input += d; });
process.stdin.on('end', () => {
  try {
    const out = sandbox.decryptBody(input);
    process.stdout.write(typeof out === 'string' ? out : JSON.stringify(out));
  } catch (e) {
    process.stderr.write('DECRYPT_ERR ' + (e && e.message ? e.message : e) + '\n');
    process.exit(1);
  }
});
