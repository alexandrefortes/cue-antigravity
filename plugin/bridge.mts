import { spawn } from "node:child_process";
import { existsSync, lstatSync, readdirSync, readFileSync, realpathSync, statSync } from "node:fs";
import { createHash } from "node:crypto";
import { basename, dirname, isAbsolute, join } from "node:path";
import { fileURLToPath } from "node:url";
import { createInterface } from "node:readline";

type Args = Record<string, unknown>;
const bridgeVersion = "0.5.0";
const personalMarket = "cue-personal";
const personalPackage = "cue-antigravity";
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const hexProject = /^[0-9a-f]{24}$/;
const fullContainer = /^[0-9a-f]{64}$/;
const packageDir = realpathSync.native(fileURLToPath(new URL(".", import.meta.url)));

function readJson(path: string) {
  return JSON.parse(readFileSync(path, "utf8"));
}

function pathKey(path: string) {
  return process.platform === "win32" ? path.toLowerCase() : path;
}

function samePath(left: string, right: string) {
  return pathKey(left) === pathKey(right);
}

function checkoutRoot(path: unknown): string {
  if (typeof path !== "string" || !isAbsolute(path) ||
      (process.platform === "win32" && !/^[A-Z]:[\\/]/i.test(path))) {
    throw Error("O host não confirmou um caminho absoluto de checkout local");
  }
  let folder = realpathSync.native(path);
  if (!statSync(folder).isDirectory()) throw Error("O contexto do host não é um diretório");
  while (true) {
    const marker = lstatSync(join(folder, ".git"), { throwIfNoEntry: false });
    if (marker) {
      if (!marker.isDirectory() || marker.isSymbolicLink()) {
        throw Error("O checkout requer uma raiz Git com diretório .git local");
      }
      return folder;
    }
    const parent = dirname(folder);
    if (folder === parent || basename(folder).toLowerCase() === ".git") break;
    folder = parent;
  }
  throw Error("O contexto do host não contém uma raiz Git local");
}

type Installation = { mode: "personal"; profile: string; python: string } |
  { mode: "legacy"; root: string; project: string; package: string; marketplace: string };

function installation(): Installation {
  const hostFile = join(packageDir, "runtime", "host.json");
  if (existsSync(hostFile)) {
    const host = readJson(hostFile);
    if (typeof host.profile !== "string" || !isAbsolute(host.profile) ||
        typeof host.python !== "string" || !isAbsolute(host.python)) throw Error("Instalação pessoal inválida");
    const profile = realpathSync.native(host.profile);
    const source = join(profile, "cue", "marketplace", "plugins", personalPackage);
    const cache = join(profile, "plugins", "cache", personalMarket, personalPackage, bridgeVersion);
    if (!samePath(packageDir, source) && !samePath(packageDir, cache)) {
      throw Error("O pacote não corresponde à instalação pessoal deste perfil");
    }
    return { mode: "personal", profile, python: realpathSync.native(host.python) };
  }
  const personalCache = basename(dirname(packageDir)) === personalPackage &&
    basename(dirname(dirname(packageDir))) === personalMarket;
  const personalSource = basename(packageDir) === personalPackage &&
    basename(dirname(packageDir)) === "plugins" && basename(dirname(dirname(packageDir))) === "marketplace" &&
    basename(dirname(dirname(dirname(packageDir)))) === "cue";
  if (personalCache || personalSource) throw Error("A instalação pessoal não contém runtime/host.json");
  // A pre-migration project package can only operate on its existing binding.
  const binding = readJson(join(packageDir, "binding.json"));
  const root = realpathSync.native(binding.root);
  if (!hexProject.test(binding.project) || (binding.package !== "cue-" + binding.project &&
      binding.marketplace !== "cue-" + binding.project)) throw Error("Vínculo legado inválido");
  const source = join(root, "plugins", personalPackage);
  const cache = dirname(dirname(dirname(packageDir)));
  const cwd = realpathSync.native(process.cwd());
  const fromSource = samePath(packageDir, source) && samePath(cwd, root);
  const fromCache = samePath(cwd, packageDir) && basename(cache) === "cache" &&
    basename(dirname(cache)) === "plugins" && basename(dirname(packageDir)) === binding.package &&
    basename(dirname(dirname(packageDir))) === binding.marketplace;
  if (!fromSource && !fromCache) throw Error("Pacote legado fora da instalação registrada");
  return {mode:"legacy", root, project:binding.project, package:binding.package, marketplace:binding.marketplace};
}
const installed = installation();
const docker = process.platform === "win32" ? join(process.env.ProgramFiles!, "Docker", "Docker", "resources", "bin", "docker.exe") : "docker";
const string = {type:"string"};
const integer = {type:"integer"};
const task = {task:string};
const tool = (name:string, description:string, properties:Args, required:string[]) =>
  ({name, description, inputSchema:{type:"object", properties, required, additionalProperties:false}});
const delegation = {adapter:{enum:["cue-antigravity"]},key:string,goal:string,
  scope:{enum:["investigate","propose","fix"]},expected:string,previous:string,
  access:{enum:["project","text_only"],description:"project usa ferramentas nativas numa cópia autorizada. text_only usa o texto enviado e o histórico autorizado. Réplicas herdam o acesso."},
  required_evidence:{type:"array",items:{enum:["git","test"]},uniqueItems:true,
    description:"Exija git, test ou ambos quando o pedido precisar de verificação. Um teste com saída diferente de zero conta como executado."},
  test_network:{type:"boolean",description:"Solicita a rede dedicada para o teste cadastrado. Exige uma decisão assinada."},
  references:{type:"array",items:string,description:"Caminhos relativos concretos para abrir arquivos ignorados elegíveis ou arquivos distribuídos do próprio Cue. .agents/ e .codex/ na raiz são descobertos recursivamente."},
  model:{type:"string",description:"Identificador do modelo do Antigravity, conforme models."},
  effort:{type:"string",description:"Nível de raciocínio oferecido para esse modelo."}};
const required = ["key","goal","scope","expected"];
const delegationPolicy = "Por padrão, o Antigravity faz o trabalho delegado e confere as evidências. " +
  "O Codex responde com o parecer, sem reler fontes locais ou web. Só faça análise própria se o pedido exigir comparação e aproveite a que já existir.";
const tools = [
  tool("info","Conferir versão, vínculo com o projeto e caminho da ponte efetivamente carregada.",{},[]),
  tool("consult",delegationPolicy + " Envie objetivo, referências e evidência esperada. Aguarde esta chamada sem consultar progresso. Para uma lacuna no parecer, peça complemento com previous.",delegation,required),
  tool("delegate","Enfileirar tarefas paralelas. Delegue a análise e a conferência das evidências ao Antigravity. Aguarde cada ID com await_result. Para uma tarefa use consult.",delegation,required),
  tool("await_result","Aguardar passivamente o parecer compacto de uma tarefa existente ou uma aprovação pendente.",task,["task"]),
  tool("models","Descobrir os modelos e níveis de esforço anunciados pela CLI do Antigravity para este projeto.",{},[]),
  tool("list","Reencontrar tarefas deste projeto.",{state:string},[]),
  tool("status","Consultar sessão, último evento, limpeza e aprovação.",task,["task"]),
  tool("wait","Aguardar eventos após o cursor, até 15 segundos.",{...task,cursor:integer,seconds:{type:"integer",minimum:0,maximum:15}},["task"]),
  tool("result","Ler parecer paginado, atividade Git, testes e referência de proposta.",
    {...task,report_offset:{type:"integer",minimum:0},report_limit:{type:"integer",minimum:1,maximum:64000}},["task"]),
  tool("cancel","Cancelar o pedido identificado.",task,["task"]),
  tool("decision","Entregar decisão assinada pela pessoa para esta operação.",{id:string,decision:{enum:["allow","deny"]},signature:string},["id","decision","signature"]),
  tool("patch","Inspecionar um resumo da proposta. Para conteúdo integral use inspect com full=true. Também permite incorporar, retomar ou descartar.",{...task,id:string,action:{enum:["inspect","apply","resume","discard"]},full:{type:"boolean"}},["task","id","action"]),
];
function invoke(command: string, argv: string[], input = "", timeout = 35000, outputLimit = 128*1024*1024): Promise<string> {
  return new Promise((resolve, reject) => {
    const child = spawn(command, argv, {cwd: packageDir, windowsHide: true, stdio: "pipe", timeout});
    const chunks: Buffer[] = [];
    let size = 0;
    let diagnostic = "";
    child.stdout.on("data", chunk => {
      size += chunk.length;
      if (size > outputLimit) child.kill();
      else chunks.push(chunk);
    });
    child.stderr.on("data", chunk => { diagnostic = (diagnostic + chunk.toString()).slice(-1000); });
    child.stdin.on("error", () => {});
    child.on("error", reject);
    child.on("close", code => code === 0 && size <= outputLimit
      ? resolve(Buffer.concat(chunks).toString().trim())
      : reject(Error(command === docker ? "Serviço Cue indisponível. Confira Docker Desktop." :
          "Falha ao preparar o serviço do checkout: " + diagnostic.trim())));
    child.stdin.end(input);
  });
}

function verifyLegacy(bound: Extract<Installation, {mode:"legacy"}>) {
  const source = join(bound.root, "plugins", personalPackage);
  const current = readJson(join(source, "binding.json"));
  if (!samePath(realpathSync.native(source), source) || current.project !== bound.project ||
      current.package !== bound.package || current.marketplace !== bound.marketplace ||
      !samePath(realpathSync.native(current.root), bound.root)) throw Error("Vínculo legado divergente");
}

const send = (obj:Args) => process.stdout.write(JSON.stringify({jsonrpc:"2.0",...obj})+"\n");
let rootSupport = false;
let rootSequence = 0;
const rootRequests = new Map<string,(value:any)=>void>();

async function hostRoot() {
  const id = "cue-root-" + (++rootSequence);
  const roots = await new Promise<unknown>((resolve, reject) => {
    const timer = setTimeout(() => {
      rootRequests.delete(id);
      reject(Error("O host não confirmou a raiz MCP"));
    }, 3000);
    rootRequests.set(id, roots => { clearTimeout(timer); resolve(roots); });
    send({id, method:"roots/list", params:{}});
  });
  if (!Array.isArray(roots) || roots.length !== 1 || typeof roots[0]?.uri !== "string") {
    throw Error("Esperada uma única raiz MCP local");
  }
  const url = new URL(roots[0].uri);
  if (url.protocol !== "file:" || (url.hostname && url.hostname !== "localhost")) {
    throw Error("A raiz MCP não é um diretório local");
  }
  return checkoutRoot(fileURLToPath(url));
}

async function threadRoot(profile: string, threadId: string, optional = false) {
  // A native app-server tool call outside a model turn has threadId but no
  // turn metadata. Query only this exact ID in the known local Desktop schema.
  // A new/ephemeral thread may have no persisted row. Never guess its cwd.
  const files = readdirSync(profile).filter(s => /^state_\d+\.sqlite$/.test(s));
  if (!files.length && optional) return undefined;
  if (files.length !== 1 || files[0] !== "state_5.sqlite") throw Error("Índice local do chat indisponível");
  const path = join(profile, files[0]);
  if (!samePath(realpathSync.native(path), path)) throw Error("Índice local do chat redirecionado");
  const { DatabaseSync } = await import("node:sqlite");
  const db = new DatabaseSync(path, {readOnly:true});
  try {
    db.exec("PRAGMA trusted_schema=OFF; PRAGMA query_only=ON");
    const row = db.prepare("SELECT cwd FROM threads WHERE id = ? AND archived = 0").get(threadId);
    if (!row && optional) return undefined;
    if (!row) throw Error("O host ainda não confirmou o checkout deste chat. Faça a chamada em um turno Local");
    return checkoutRoot(row.cwd);
  } finally {
    db.close();
  }
}

async function route(meta: any) {
  const fromRoots = rootSupport ? await hostRoot() : undefined;
  const turn = meta?.["x-codex-turn-metadata"];
  const tid = meta?.threadId;
  if (tid !== undefined && (typeof tid !== "string" || !uuid.test(tid))) throw Error("ID de chat inválido");
  if (meta?.sessionId !== undefined && meta.sessionId !== tid) throw Error("Metadados de sessão divergentes");
  let fromTurn: string | undefined;
  if (turn !== undefined) {
    if (!turn || typeof turn !== "object" || !tid || turn.thread_id !== tid ||
        typeof turn.turn_id !== "string" || !uuid.test(turn.turn_id) ||
        (turn.session_id !== undefined && turn.session_id !== tid)) {
      throw Error("Metadados do turno não correspondem ao chat");
    }
    if (turn.workspaces !== undefined) {
      const spaces = turn.workspaces;
      if (!spaces || typeof spaces !== "object" || Array.isArray(spaces) || Object.keys(spaces).length !== 1) {
        throw Error("O turno não identifica um único checkout local");
      }
      fromTurn = checkoutRoot(Object.keys(spaces)[0]);
    }
  }
  if (fromRoots && fromTurn && !samePath(fromRoots, fromTurn)) throw Error("Raízes do host divergentes");
  const confirmed = fromTurn ?? fromRoots;
  if (installed.mode === "legacy") {
    verifyLegacy(installed);
    if (confirmed && !samePath(installed.root, confirmed)) throw Error("Checkout difere do vínculo legado");
    return {root:installed.root, via:"legacy-binding"};
  }
  if (confirmed) {
    if (fromRoots && !fromTurn && tid) {
      const recorded = await threadRoot(installed.profile, tid, true);
      if (recorded && !samePath(recorded, confirmed)) throw Error("Raiz MCP e chat Local divergentes");
    }
    return {root:confirmed, via:fromTurn ? "turn-workspace" : "mcp-roots"};
  }
  if (!tid) throw Error("O host não informou uma raiz local nem a identidade do chat. Abra um chat Local");
  const recorded = await threadRoot(installed.profile, tid);
  if (!recorded) throw Error("O chat não confirmou um checkout local");
  return {root:recorded, via:"desktop-thread"};
}

async function serviceFor(root: string) {
  if (installed.mode === "personal") {
    const raw = await invoke(installed.python,
      ["-E", "-s", "-B", join(packageDir,"runtime","setup_cue.py"), "runtime", "--root",root,"--profile",installed.profile],
      "", 90000, 65536);
    const bound = JSON.parse(raw);
    const project = createHash("sha256").update(pathKey(root).replaceAll("\\","/")).digest("hex").slice(0,24);
    if (bound.project !== project || typeof bound.root !== "string" ||
        !samePath(realpathSync.native(bound.root), root) || !fullContainer.test(bound.service)) {
      throw Error("O serviço retornado diverge do checkout ativo");
    }
    return {project, service:bound.service};
  }
  const {project} = installed;
  const rows = await invoke(docker, ["ps","-a","--no-trunc","--format","{{.ID}} {{.Names}} {{.State}}",
    "--filter","label=io.cue.project="+project,"--filter","label=io.cue.role=service"]);
  const ids = rows.split("\n").filter(Boolean).map(line=>line.trim().split(/\s+/))
    .filter(([id,name,state])=>!(state==="exited" && name==="cue-rollback-"+project+"-"+id.slice(0,12)));
  if (ids.length !== 1 || !fullContainer.test(ids[0][0])) throw Error("Serviço legado ausente ou ambíguo");
  return {project, service:ids[0][0]};
}

async function rpc(name: string, args: Args, meta: unknown) {
  const {root, via} = await route(meta);
  const {project, service} = await serviceFor(root);
  const raw = await invoke(docker,["exec","-i",service,"python","-m","cue.service","rpc"],
    JSON.stringify({project,tool:name,args})+"\n",
    ["consult","await_result"].includes(name) ? 950000 : name==="models" ? 45000 : 35000);
  const reply = JSON.parse(raw);
  if (reply.error) throw Error(reply.error);
  if (name !== "info") return reply.ok;
  if (reply.ok.project !== project || (installed.mode === "personal" &&
      (typeof reply.ok.root !== "string" || !samePath(realpathSync.native(reply.ok.root), root)))) {
    throw Error("O serviço respondeu com outro checkout");
  }
  return {...reply.ok, root, bridge_version:bridgeVersion, loaded_package:packageDir, routing_source:via,
    package:installed.mode === "personal" ? personalPackage : installed.package,
    marketplace:installed.mode === "personal" ? personalMarket : installed.marketplace};
}
async function receive(m:any) {
  if (!m.method && rootRequests.has(m.id)) {
    rootRequests.get(m.id)!(m.result?.roots);
    rootRequests.delete(m.id);
    return;
  }
  if (m.id===undefined) return;
  try {
    let result:unknown;
    if (m.method==="initialize") {
      rootSupport = !!m.params?.capabilities?.roots;
      const versions = ["2025-11-25","2025-06-18","2025-03-26","2024-11-05"];
      const requested = m.params?.protocolVersion;
      result = {protocolVersion:versions.includes(requested)?requested:versions[0],capabilities:{tools:{}},
                serverInfo:{name:"cue",version:bridgeVersion},
                instructions:delegationPolicy + " Use consult uma vez e aguarde o retorno da chamada. Para modelo e esforço veja models. Para a fila use list com {}."};
    } else if (m.method==="ping") result={};
    else if (m.method==="tools/list") {
      // Discovery runs before a Desktop turn; no project service is started here.
      if (installed.mode === "legacy") {
        try { await route(m.params?._meta); result = {tools}; }
        catch { result = {tools:[]}; }
      } else result = {tools};
    } else if (m.method==="tools/call") {
      const spec = tools.find(t => t.name === m.params?.name);
      if (!spec) throw Error("Ferramenta desconhecida");
      const args = m.params.arguments ?? {};
      try {
        if (typeof args !== "object" || Array.isArray(args) ||
            Object.keys(args).some(k => !Object.hasOwn(spec.inputSchema.properties, k)) ||
            spec.inputSchema.required.some(k => !Object.hasOwn(args, k))) throw Error("Argumentos fora do contrato");
        const data = await rpc(spec.name, args, m.params._meta);
        result = {content:[{type:"text",text:JSON.stringify(data)}]};
      } catch(e) {
        result = {isError:true,content:[{type:"text",text:e instanceof Error?e.message:String(e)}]};
      }
    } else {
      send({id:m.id,error:{code:-32601,message:"Método desconhecido"}});
      return;
    }
    send({id:m.id,result});
  } catch(e) {
    send({id:m.id,error:{code:-32602,message:e instanceof Error?e.message:String(e)}});
  }
}
for await (const line of createInterface({input:process.stdin})) {
  try { void receive(JSON.parse(line)); }
  catch { send({id:null,error:{code:-32700,message:"JSON inválido"}}); }
}
