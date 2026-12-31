import { bootstrap, bootstrapWorker } from '@vendure/core';
import cluster from 'node:cluster';
import { config } from './vendure-config';
// one image, two roles (Vendure's documented server + worker deployment). The server role runs SERVER_PROCESSES instances
// on one port (Vendure's horizontal-scaling guide: PM2 cluster mode, which is node:cluster): one Node process uses one core.
const fail = (e: unknown) => { console.error(e); process.exit(1); };
const n = Number(process.env.SERVER_PROCESSES || 1);
if (process.env.VENDURE_WORKER === '1') bootstrapWorker(config).then((w) => w.startJobQueue()).catch(fail);
else if (cluster.isPrimary && n > 1) {
  for (let i = 0; i < n; i++) cluster.fork();
  cluster.on('exit', (w, code) => { console.error(`server process ${w.process.pid} exited (${code}), restarting`); cluster.fork(); });
} else bootstrap(config).catch(fail);
