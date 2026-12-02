"use strict";
// Viajes de PR (SAICA): foto del albarán → revisar → guardar en Odoo y descargar la orden de transporte.
// Usa las utilidades de app.js ($, h, post, api, busy, showError, go, state, loadPdf, abrirPdf…).

const pr = { viaje: null, vehiculos: null, puntos: [], oficina: false };   // oficina: entra desde «Oficina Sevilla»
const MAX_LADO = 1600;   // la foto se reduce en el móvil: se lee bien, sube en un momento y caben todas en el correo del tren

$("btn-pr").addEventListener("click", () => { pr.oficina = false; go("pr-foto"); });
$("of-registrar").addEventListener("click", () => { pr.oficina = true; go("pr-foto"); });
document.addEventListener("click", (e) => { if (e.target.closest(".pr-volver")) go(pr.oficina ? "pr-oficina" : "menu"); });
$("btn-pr-oficina").addEventListener("click", () => { go("pr-oficina"); revisarSharePoint("sp-aviso-oficina"); });
$("btn-pr-almacen").addEventListener("click", () => abrirAlmacen(false));
$("of-tren").addEventListener("click", () => {
  $("tren-paso1").hidden = false; $("tren-paso2").hidden = true; $("tren-hecho").hidden = true;
  go("pr-tren");
  pintarTrenActual();
});

// Tren cargado ahora: el nº de convoy de entrada (el del listado) no es el de salida; la oficina lo pone o lo corrige aquí.
async function pintarTrenActual() {
  $("tren-actual").hidden = true; $("tren-actual-ok").hidden = true; $("tren-bloqueado").hidden = true; $("tren-subir").hidden = false;
  $("tren-comp-ok").hidden = true;
  try {
    const e = await api("/api/pr/tren/actual");
    $("tren-actual-txt").textContent = `Tren ${e.tren} de fecha ${fechaEs(e.fecha)}` + (e.convoy ? ` · convoy de entrada ${e.convoy}` : "") +
      (e.terminado ? ". TERMINADO." : ". Cargándose.");
    $("tren-salida").value = e.convoy_salida || "";
    $("tren-salida-campos").hidden = e.terminado;
    $("tren-actual-fin").hidden = !e.terminado;
    $("tren-actual").hidden = false;
    // Para cargar otro tren, el actual tiene que estar terminado
    $("tren-bloqueado").hidden = e.terminado;
    $("tren-subir").hidden = !e.terminado;
    $("tren-bloqueado-txt").textContent = `Para cargar la composición de otro tren, antes hay que terminar el tren ${e.tren}.`;
    pintarComposicion(e);
  } catch {
    $("tren-comp").hidden = true; /* todavía no hay ningún tren */
    try { pintarSegregados((await api("/api/pr/tren/segregados")).segregados || [], null); } catch { $("tren-seg").hidden = true; }
  }
}

// Composición del tren cargado: cada vagón con sus cajas; «Segregar» lo aparta del tren y lo deja en «Vagones segregados».
function pintarComposicion(e) {
  const comp = e.composicion || [];
  $("tren-comp").hidden = !comp.length;
  const abierto = !e.terminado;
  const seg = comp.filter((g) => g.segregado).length;
  $("tren-comp-lista").replaceChildren(
    h("p", { class: "hint" }, `${comp.length - seg} vagones en el tren` + (seg ? ` · ${seg} segregado${seg === 1 ? "" : "s"}` : "") + "."),
    ...comp.map((g, i) => h("div", { class: "vagon" + (g.segregado ? " segregado" : "") },
      h("div", { class: "vagon-cab" },
        h("span", {}, h("b", {}, `${i + 1}`), ` · Vagón ${g.vagon}`, g.segregado ? h("b", { class: "seg-tag" }, " SEGREGADO") : null),
        abierto && !g.segregado ? h("span", { class: "vagon-mover" },
          h("button", { type: "button", class: "btn ghost mini",
            disabled: i === 0 ? "" : null, onclick: () => moverVagon(g.vagon, "subir") }, "▲"),
          h("button", { type: "button", class: "btn ghost mini",
            disabled: i === comp.length - 1 ? "" : null, onclick: () => moverVagon(g.vagon, "bajar") }, "▼")) : null,
        abierto && !g.segregado ? h("button", { type: "button", class: "btn ghost mini", onclick: () => segregarVagon(g) }, "Segregar") : null),
      ...(g.cajas.length > 1 ? g.cajas.flatMap((caja, j) => [
        h("div", { class: "fila" }, h("span", { class: "code" }, caja)),
        j < g.cajas.length - 1 && abierto && !g.segregado ? h("div", { class: "fila intercambio" },
          h("button", { type: "button", class: "btn ghost mini intercambio-btn",
            title: "Intercambiar estas dos cajas", onclick: () => intercambiarCajasComp(g.vagon, caja) }, "⇅")) : null
      ]).filter(x => x) : [h("div", { class: "fila" }, h("span", { class: "code" }, g.cajas.join(" · ")))]),
      g.cargas ? h("div", { class: "fila", style: "font-size: 0.85em; color: #666" },
        `${g.cargas} carga${g.cargas === 1 ? "" : "s"} asignada${g.cargas === 1 ? "" : "s"}`) : null)));
  pintarSegregados(e.segregados || [], e.tren && abierto ? e.tren : null);
}
function avisoComp(txt) { $("tren-comp-ok").textContent = txt; $("tren-comp-ok").hidden = false; }
const nCargas = (n) => `${n} carga${n === 1 ? "" : "s"}`;
function confirmarSeg(txt, accion) {
  clearError();
  state.onConfirm = async () => {
    $("confirm").hidden = true;
    try { await accion(); } catch (err) { showError(err.message); } finally { busy(null); state.onConfirm = null; }
  };
  $("confirm-txt").textContent = txt;
  $("confirm").hidden = false;
  $("btn-no").focus();
}
function segregarVagon(g) {
  confirmarSeg(`El vagón ${g.vagon} (${g.cajas.join(", ")}) sale de este tren: no irá en la Excel ni en el almacén.` +
    (g.cargas ? ` Sus cargas (${nCargas(g.cargas)}) se quedan en sus cajas; podrás quitarlas una a una.` : "") +
    " Queda en «Vagones segregados» para agregarlo a un tren o eliminarlo.", async () => {
    busy("Segregando el vagón…");
    const r = await post("/api/pr/tren/segregar", { vagon: g.vagon });
    if (r.simulado) return showError("Modo de prueba: no se ha guardado nada.");
    pintarComposicion(r);
    avisoComp(`Vagón ${g.vagon} segregado. Está abajo, en «Vagones segregados».`);
  });
}

// Vagones segregados en espera (solo en esta pantalla, nunca en la del almacén): Agregar al tren abierto, Eliminar, o quitar cargas.
function pintarSegregados(lista, trenAbierto) {
  $("tren-seg").hidden = !lista.length;
  $("tren-seg-lista").replaceChildren(...lista.map((s) => {
    const cargas = s.cajas.filter((c) => c.carga).length;
    return h("div", { class: "vagon segregado" },
      h("div", { class: "vagon-cab" },
        h("span", {}, `Vagón ${s.vagon}`, h("small", {}, ` · del tren ${s.tren_origen}` + (s.fecha ? ` (${fechaEs(s.fecha)})` : "") + ` · ${nCargas(cargas)}`))),
      ...s.cajas.map((c) => h("div", { class: "fila" },
        h("span", {}, h("span", { class: "code" }, c.caja_movil), " · ",
          c.carga ? `${c.carga.codigo_paper || c.carga.albaran || c.carga.bulto}` + (c.carga.lugar ? ` · ${c.carga.lugar}` : "")
            : c.vacia ? "vacía" : "sin carga",
          c.observaciones ? h("small", { class: "nota" }, ` · ${c.observaciones}`) : null),
        c.carga ? h("button", { type: "button", class: "btn ghost mini", onclick: () => quitarDeSegregado(s, c) }, "Quitar") : null)),
      h("div", { class: "acciones" },
        h("button", { type: "button", class: "btn secondary mini", disabled: !trenAbierto, title: trenAbierto ? "" : "No hay un tren abierto",
          onclick: () => agregarSegregado(s, trenAbierto) }, trenAbierto ? `Agregar al tren ${trenAbierto}` : "Agregar (no hay tren abierto)"),
        h("button", { type: "button", class: "btn ghost mini peligro", onclick: () => eliminarSegregado(s, cargas) }, "Eliminar")));
  }));
}
function quitarDeSegregado(s, c) {
  const nombre = c.carga.codigo_paper || c.carga.albaran || c.carga.bulto;
  confirmarSeg(`La carga ${nombre} sale de la caja ${c.caja_movil} del vagón ${s.vagon} y vuelve a stock.`, async () => {
    busy("Quitando la carga…");
    const r = await post("/api/pr/tren/segregados/quitar", { bulto_id: c.carga.bulto_id });
    if (r.simulado) return showError("Modo de prueba: no se ha guardado nada.");
    r.composicion ? pintarComposicion(r) : pintarSegregados(r.segregados || [], null);
    avisoComp(`Carga ${nombre} quitada: vuelve a stock.`);
  });
}
function agregarSegregado(s, tren) {
  const cargas = s.cajas.filter((c) => c.carga).length;
  confirmarSeg(`El vagón ${s.vagon} entra en el tren ${tren}` + (cargas ? ` con sus cargas (${nCargas(cargas)}).` : ".") +
    (s.tren_origen !== tren ? " Sus cajas se añaden al final de la composición." : ""), async () => {
    busy("Agregando el vagón…");
    const r = await post("/api/pr/tren/segregados/agregar", { vagon: s.vagon });
    if (r.simulado) return showError("Modo de prueba: no se ha guardado nada.");
    pintarComposicion(r);
    avisoComp(`Vagón ${s.vagon} agregado al tren ${tren}.`);
  });
}
function eliminarSegregado(s, cargas) {
  confirmarSeg(`¿Eliminar el vagón segregado ${s.vagon}? No se podrá agregar a ningún tren.` +
    (cargas ? ` Sus cargas (${nCargas(cargas)}) vuelven a stock.` : ""), async () => {
    busy("Eliminando el vagón…");
    const r = await post("/api/pr/tren/segregados/eliminar", { vagon: s.vagon });
    if (r.simulado) return showError("Modo de prueba: no se ha guardado nada.");
    r.composicion ? pintarComposicion(r) : pintarSegregados(r.segregados || [], null);
    avisoComp(`Vagón ${s.vagon} eliminado.` + (r.a_stock && r.a_stock.length ? ` Vuelven a stock: ${r.a_stock.join(", ")}.` : ""));
  });
}
$("tren-ir-terminar").addEventListener("click", () => abrirAlmacen(true));
$("tren-ir-modificar").addEventListener("click", () => abrirAlmacen(true));
$("tren-actual").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  clearError();
  busy("Guardando…");
  try {
    const r = await post("/api/pr/tren/salida", { convoy_salida: $("tren-salida").value.trim() });
    if (r.simulado) showError("Modo de prueba: no se ha guardado nada.");
    else {
      $("tren-salida").value = r.convoy_salida || "";
      $("tren-actual-ok").textContent = r.convoy_salida ? `Convoy de salida ${r.convoy_salida} guardado. La Excel del tren y las cargas ya lo llevan.` : "Convoy de salida borrado.";
      $("tren-actual-ok").hidden = false;
    }
  } catch (e) { showError(e.message); } finally { busy(null); }
});
$("of-asignar").addEventListener("click", () => abrirAlmacen(true));
$("of-completar").addEventListener("click", () => {
  pr.oficina = true;
  $("pr-completar").hidden = true; $("pr-completar-ok").hidden = true; $("pr-buscar").value = "";
  $("pr-m-avisos").replaceChildren();
  go("pr-completar");
});
$("pr-otra-foto").addEventListener("click", () => go("pr-foto"));

// ---------- 1. foto ----------
function leerArchivo(file) {
  return new Promise((ok, mal) => {
    const r = new FileReader();
    r.onload = () => ok(String(r.result).split(",")[1]);
    r.onerror = () => mal(new Error("No se ha podido leer el archivo."));
    r.readAsDataURL(file);
  });
}
async function reducir(file) {
  if (file.type === "application/pdf") return { archivo_b64: await leerArchivo(file), tipo: "application/pdf" };
  try {
    const bmp = await createImageBitmap(file, { imageOrientation: "from-image" });
    const k = Math.min(1, MAX_LADO / Math.max(bmp.width, bmp.height));
    const c = document.createElement("canvas");
    c.width = Math.round(bmp.width * k); c.height = Math.round(bmp.height * k);
    c.getContext("2d").drawImage(bmp, 0, 0, c.width, c.height);
    const blob = await new Promise((ok) => c.toBlob(ok, "image/jpeg", 0.8));
    return { archivo_b64: await leerArchivo(blob), tipo: "image/jpeg" };
  } catch {   // formato que el navegador no sabe redibujar: se manda tal cual
    if (file.size > 4_000_000) throw new Error("La foto es demasiado grande. Hazla de nuevo con la cámara de la app.");
    return { archivo_b64: await leerArchivo(file), tipo: file.type || "image/jpeg" };
  }
}
async function alElegir(ev) {
  const file = ev.target.files && ev.target.files[0];
  ev.target.value = "";   // así se puede volver a elegir la misma foto
  if (!file) return;
  clearError();
  let foto;
  try { foto = await escanearDocumento(file); } catch (e) { return showError(e.message); }
  if (!foto) return;   // ha cancelado el encuadre
  busy("Leyendo el albarán…");
  try {
    const r = await post("/api/pr/leer-albaran", foto);
    pr.viaje = r.viaje; pr.vehiculos = r.vehiculos || null; pr.puntos = r.puntos || []; pr.foto = foto;
    pr.docs = { albaran: foto, di: null };
    pintarRevision();
    go("pr-revisar");
  } catch (e) { showError(e.message); } finally { busy(null); }
}
$("pr-camara").addEventListener("change", alElegir);
$("pr-archivo").addEventListener("change", alElegir);

// ---------- 2. revisar ----------
// Dígito de control de un contenedor (ISO 6346): 4 letras + 6 cifras + dígito.
function contenedorValido(c) {
  if (!/^[A-Z]{4}\d{7}$/.test(c)) return false;
  const valores = {}; let v = 10;
  for (const l of "ABCDEFGHIJKLMNOPQRSTUVWXYZ") { if (v % 11 === 0) v++; valores[l] = v++; }
  let total = 0;
  for (let i = 0; i < 10; i++) total += (/[A-Z]/.test(c[i]) ? valores[c[i]] : Number(c[i])) * 2 ** i;
  return total % 11 % 10 === Number(c[10]);
}
const val = (id) => $(id).value.trim();
const limpiaPlaca = (t) => t.toUpperCase().replace(/[^A-Z0-9]/g, "");

// La fecha se ve en el formato del móvil (en inglés, el 1 de diciembre sale «12/01/2026»): debajo, escrita en letra.
function fechaEnLetra() {
  const f = $("pr-fecha").value;
  $("pr-fecha-txt").textContent = f ? "Fecha de carga: " + new Date(f + "T12:00:00").toLocaleDateString("es-ES",
    { weekday: "long", day: "numeric", month: "long", year: "numeric" }) + ". Si no es la del albarán, cámbiala." : "Pon la fecha de carga.";
}
$("pr-fecha").addEventListener("input", fechaEnLetra);
function pintarRevision() {
  const v = pr.viaje;
  $("pr-punto").replaceChildren(
    h("option", { value: "" }, "— Elige el punto de carga —"),
    ...pr.puntos.map((p) => h("option", { value: p.clave, selected: v.punto && v.punto.clave === p.clave }, p.nombre)));
  $("pr-fecha").value = v.fecha || "";
  fechaEnLetra();
  $("pr-hora").value = v.hora || "";
  $("pr-albaran").value = v.albaran || "";
  $("pr-tractora").value = v.tractora || "";
  $("pr-remolque").value = v.remolque || "";
  $("pr-bultos").value = v.bultos ?? "";
  $("pr-peso").value = v.peso_kg ? fmtNum(v.peso_kg) : "";
  $("pr-paper").value = v.codigo_paper || "";
  $("pr-contenedor").value = v.contenedor || "";
  pintarAvisos();
  pintarDocsRegistro();
}

// ---------- documentos de cada carga: foto del albarán y DI (documento de identificación de residuos) ----------
const DOCS = [["albaran", "Foto del albarán"], ["di", "DI de residuos"]];
const MAX_DOC_B64 = 2_600_000, MAX_ENVIO_B64 = 4_000_000;   // Vercel admite ~4,5 MB por envío
async function leerDocumento(file) {
  const d = await escanearDocumento(file);
  if (!d) return null;
  if (d.archivo_b64.length > MAX_DOC_B64) throw new Error("El archivo es demasiado grande. Haz una foto del documento en vez de subir el PDF.");
  return d;
}
function tamañoEnvio(...archivos) { return archivos.reduce((n, a) => n + (a ? a.archivo_b64.length : 0), 0); }

// tiene: lo que ya está guardado en Odoo {albaran, di}; nuevos: archivos elegidos ahora {albaran, di}
function pintarDocs(id, tiene, nuevos, soloDi) {
  $(id).replaceChildren(h("h2", {}, "Documentos para el cliente"), ...DOCS.map(([doc, nombre]) => {
    const nuevo = nuevos[doc], ok = !!(nuevo || tiene[doc]);
    const estado = nuevo ? (tiene[doc] ? "Nuevo: sustituye al guardado al pulsar Guardar" : "Listo: se guarda al pulsar Guardar")
      : tiene[doc] ? "Guardado" : "Falta";
    const elegir = async (ev) => {
      const f = ev.target.files && ev.target.files[0];
      ev.target.value = "";
      if (!f) return;
      clearError();
      try { const d = await leerDocumento(f); if (d) { nuevos[doc] = d; pintarDocs(id, tiene, nuevos, soloDi); } }
      catch (e) { showError(e.message); }
    };
    const cam = h("input", { type: "file", accept: "image/*", capture: "environment", class: "oculto", id: `${id}-${doc}-cam`, onchange: elegir });
    const arc = h("input", { type: "file", accept: "image/*,application/pdf", class: "oculto", id: `${id}-${doc}-arc`, onchange: elegir });
    const botones = soloDi && doc === "albaran" ? [] : [cam, arc,
      h("label", { class: "btn secondary small", for: cam.id }, ok ? "Hacer otra foto" : "Hacer foto"),
      h("label", { class: "btn ghost small", for: arc.id }, "Elegir foto o PDF")];
    return h("div", { class: "doc " + (ok ? "ok" : "falta") },
      h("span", {}, h("b", {}, (ok ? "✓ " : "✗ ") + nombre), h("br"), h("span", { class: "hint" }, estado)),
      botones.length ? h("span", { class: "doc-botones" }, ...botones) : null);
  }));
}
function pintarDocsRegistro() {
  if (!pr.docs) pr.docs = { albaran: pr.foto || null, di: null };
  pintarDocs("pr-docs", { albaran: false, di: false }, pr.docs, true);
}

function pintarAvisos() {
  const v = pr.viaje, caja = $("pr-avisos");
  const lista = [];
  if (!v.punto && !val("pr-punto")) {
    lista.push(h("div", { class: "banner bad" }, "Punto de carga no reconocido" + (v.punto_texto ? ` («${v.punto_texto}»)` : "") +
      ". Si no está en la lista, no se puede guardar: ya se ha avisado a la oficina."));
  }
  const veh = pr.vehiculos;
  for (const clave of ["tractora", "remolque"]) {
    const d = veh && veh[clave];
    if (!d || d.existe || limpiaPlaca(val("pr-" + clave)) !== d.matricula) continue;
    if (d.parecidas.length) {
      lista.push(h("div", { class: "banner warn" }, `La ${clave} ${d.matricula} no está dada de alta. ¿Es alguna de estas?`,
        h("div", { class: "sugg" }, d.parecidas.map((p) => h("button", { type: "button", class: "btn", onclick: () => {
          $("pr-" + clave).value = p; d.matricula = p; d.existe = true; pintarAvisos(); comprobarVehiculos();
        } }, p)))));
    } else {
      lista.push(h("div", { class: "banner warn" }, `La ${clave} ${d.matricula} no está dada de alta. Revísala.`));
    }
  }
  for (const a of v.avisos || []) lista.push(h("div", { class: "banner warn" }, a));
  if ((v.pendientes || []).length) {
    lista.push(h("div", { class: "banner info" }, "Falta en el albarán: " + v.pendientes.join(", ") + ". Se puede guardar igual."));
  }
  caja.replaceChildren(...lista);
  $("pr-colaborador").textContent = veh && veh.colaborador ? "Transportista: " + veh.colaborador : "";
  const punto = val("pr-punto");
  $("pr-cont-campo").hidden = !(punto === "LEOPROEX" || val("pr-contenedor"));
}
$("pr-punto").addEventListener("change", pintarAvisos);

let temporizador = null;
async function comprobarVehiculos() {
  try {
    const q = new URLSearchParams({ tractora: limpiaPlaca(val("pr-tractora")), remolque: limpiaPlaca(val("pr-remolque")) });
    pr.vehiculos = await post("/api/pr/comprobar-vehiculos?" + q, {});
    pintarAvisos();
  } catch { /* sin conexión o en modo de prueba: se comprobará al guardar */ }
}
for (const id of ["pr-tractora", "pr-remolque"]) {
  $(id).addEventListener("input", () => { clearTimeout(temporizador); temporizador = setTimeout(comprobarVehiculos, 700); });
}

function recoger() {
  const punto = val("pr-punto");
  if (!punto) throw new Error("Elige el punto de carga.");
  if (!val("pr-fecha")) throw new Error("Pon la fecha de carga.");
  if (!val("pr-albaran")) throw new Error("Pon el número de albarán.");
  if (!limpiaPlaca(val("pr-tractora"))) throw new Error("Pon la matrícula de la tractora.");
  const peso = val("pr-peso") ? parseNum(val("pr-peso")) : null;
  if (peso !== null && (Number.isNaN(peso) || peso <= 0)) throw new Error("Revisa el peso.");
  const bultos = val("pr-bultos") ? parseNum(val("pr-bultos")) : null;
  if (bultos !== null && (Number.isNaN(bultos) || !Number.isInteger(bultos))) throw new Error("Revisa las balas.");
  const paper = limpiaPlaca(val("pr-paper"));
  if (paper && !/^S\d{12}$/.test(paper)) throw new Error("El código de carga Paper es una S y 12 cifras (o déjalo en blanco).");
  const cont = limpiaPlaca(val("pr-contenedor"));
  if (cont && !contenedorValido(cont)) throw new Error("El contenedor no es correcto (no cuadra el último dígito). Corrígelo o déjalo en blanco y lo completa la oficina.");
  return { ...pr.viaje, punto: { clave: punto }, fecha: val("pr-fecha"), hora: val("pr-hora"), albaran: val("pr-albaran").replace(/\s/g, ""),
    tractora: limpiaPlaca(val("pr-tractora")), remolque: limpiaPlaca(val("pr-remolque")), bultos, peso_kg: peso,
    codigo_paper: paper, contenedor: limpiaPlaca(val("pr-contenedor")) };
}

$("pr-guardar").addEventListener("click", () => {
  clearError();
  let datos;
  try { datos = recoger(); } catch (e) { return showError(e.message); }
  const docs = pr.docs || {};
  if (tamañoEnvio(docs.albaran, docs.di) > MAX_ENVIO_B64) return showError("Los documentos pesan demasiado juntos. Haz una foto del DI en vez de subir el PDF.");
  state.onConfirm = () => guardar(datos);
  $("confirm-txt").textContent = "Se guardará el viaje en el pedido del mes y se generará la orden de transporte." +
    (docs.di ? "" : " OJO: falta el DI de residuos. El viaje se guarda igual y queda pendiente hasta que se añada (Oficina › Modificar una carga).");
  $("confirm").hidden = false;
  $("btn-no").focus();
});

async function guardar(datos) {
  $("confirm").hidden = true;
  busy("Guardando el viaje y generando la orden…");
  try {
    const docs = pr.docs || {};
    const r = await post("/api/pr/registrar", { viaje: datos, foto: docs.albaran || pr.foto || null, di: docs.di || null });
    pintarHecho(r);
    go("pr-hecho");
  } catch (e) { showError(e.message); } finally { busy(null); state.onConfirm = null; }
}

// ---------- 3. hecho ----------
function pintarHecho(r) {
  const cuerpo = [];
  const mark = h("div", { class: "done-mark" });
  mark.innerHTML = CHECK_SVG;
  if (r.simulado) {
    $("pr-hecho-titulo").textContent = "Prueba sin guardar";
    cuerpo.push(h("div", { class: "banner info" }, "La app está en modo de prueba: no se ha guardado nada."));
  } else if (r.duplicado) {
    $("pr-hecho-titulo").textContent = "Este albarán ya estaba guardado";
    cuerpo.push(h("p", {}, `No se ha creado nada nuevo. Bulto ${r.bulto}.`));
  } else {
    $("pr-hecho-titulo").textContent = "Orden generada";
    cuerpo.push(mark, h("p", {}, `Viaje guardado en el pedido ${r.pedido} (bulto ${r.bulto}).`));
  }
  if (r.aviso_pdf) cuerpo.push(h("div", { class: "banner warn" }, r.aviso_pdf));
  if (r.faltan_docs && r.faltan_docs.length) cuerpo.push(h("div", { class: "banner warn" },
    `Falta: ${r.faltan_docs.join(" y ")}. Se puede añadir después en Oficina › Modificar una carga.`));
  $("pr-hecho-cuerpo").replaceChildren(...cuerpo);
  const hayPdf = !!(r.pdf && r.pdf.id);
  state.pdfUrl = hayPdf ? `/api/pdf/${r.pdf.id}?token=${encodeURIComponent(r.pdf.token || "")}` : null;
  state.pdfBlob = null; state.pdfLoading = null;
  state.pdfName = `orden-${r.bulto || "PR"}.pdf`;
  if (hayPdf) loadPdf().catch(() => { /* se reintenta al pulsar */ });
  $("pr-abrir").hidden = !hayPdf; $("pr-descargar").hidden = !hayPdf;
  $("pr-compartir").hidden = !(hayPdf && navigator.canShare && navigator.share);
}
$("pr-abrir").addEventListener("click", abrirPdf);
$("pr-descargar").addEventListener("click", descargarPdf);
$("pr-compartir").addEventListener("click", compartirPdf);

// ---------- oficina: completar un viaje ----------
let bultoActual = null;
$("pr-buscar-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  clearError();
  $("pr-completar-ok").hidden = true;
  $("pr-m-avisos").replaceChildren();
  const q = val("pr-buscar");
  if (!q) return;
  busy("Buscando…");
  pr.fotoMod = null;   // buscada a mano: sin foto nueva
  try { mostrarCarga(await api("/api/pr/buscar?q=" + encodeURIComponent(q))); }
  catch (e) { $("pr-completar").hidden = true; showError(e.message); } finally { busy(null); }
});

// Modificar con la foto: se lee el albarán, se busca su viaje y se proponen los datos leídos (con lo que hay ahora en Odoo al lado).
async function modificarConFoto(ev) {
  const file = ev.target.files && ev.target.files[0];
  ev.target.value = "";
  if (!file) return;
  clearError();
  $("pr-completar-ok").hidden = true;
  $("pr-m-avisos").replaceChildren();
  let foto;
  try { foto = await escanearDocumento(file); } catch (e) { return showError(e.message); }
  if (!foto) return;
  busy("Leyendo el albarán…");
  try {
    const leido = await post("/api/pr/leer-albaran", foto);
    const v = leido.viaje;
    pr.fotoMod = foto;
    let r = null;
    for (const q of [v.albaran, v.codigo_paper].filter(Boolean)) {
      try { r = await api("/api/pr/buscar?q=" + encodeURIComponent(q)); break; } catch (e) { if (e.code !== "no_encontrado") throw e; }
    }
    if (!r) {
      $("pr-completar").hidden = true;
      $("pr-m-avisos").replaceChildren(h("div", { class: "banner warn" },
        `El albarán ${v.albaran || "(sin número)"} no está registrado todavía.`,
        h("div", { class: "sugg" }, h("button", { type: "button", class: "btn", onclick: () => {
          pr.viaje = v; pr.vehiculos = leido.vehiculos || null; pr.puntos = leido.puntos || []; pr.oficina = true; pr.foto = foto;
          pr.docs = { albaran: foto, di: null };
          pintarRevision(); go("pr-revisar");
        } }, "Registrarlo ahora"))));
      return;
    }
    mostrarCarga(r);
    $("pr-buscar").value = v.albaran || "";
    // lo leído en la foto sustituye a lo que hay en Odoo (se ve al lado para revisarlo antes de guardar)
    const propuesta = [["pr-c-paper", v.codigo_paper, r.bulto.carrier_tracking_ref], ["pr-c-bultos", v.bultos, r.bulto.number_of_packages],
      ["pr-c-peso", v.peso_kg, r.bulto.shipping_weight], ["pr-c-contenedor", v.contenedor, ""]];
    const cambios = [];
    for (const [id, leidoV, actual] of propuesta) {
      if (leidoV == null || leidoV === "" || String(leidoV) === String(actual || "")) continue;
      $(id).value = id === "pr-c-peso" ? fmtNum(leidoV) : leidoV;
      cambios.push(`${$(id).labels[0].textContent}: ${actual ? (id === "pr-c-peso" ? fmtNum(actual) : actual) : "vacío"} → ${$(id).value}`);
    }
    $("pr-m-avisos").replaceChildren(
      h("div", { class: "banner info" }, (cambios.length ? "Leído en el albarán (revisa y pulsa Guardar): " + cambios.join(" · ") :
        "Lo leído en el albarán coincide con lo que hay en Odoo.") + " Al guardar se guarda también esta foto del albarán."),
      ...(v.avisos || []).map((a) => h("div", { class: "banner warn" }, a)));
  } catch (e) { showError(e.message); } finally { busy(null); }
}
$("pr-m-camara").addEventListener("change", modificarConFoto);
$("pr-m-archivo").addEventListener("change", modificarConFoto);

function mostrarCarga(r) {
  {
    bultoActual = r.bulto;
    const d = r.datos || {};
    $("pr-completar-titulo").replaceChildren(h("span", {}, "Albarán " + (d.albaran || "—")), h("span", { class: "code" }, r.bulto.name));
    $("pr-completar-datos").textContent = [(r.bulto.shipping_origin_id || [])[1], (r.bulto.pickup_date || "").slice(0, 10)].filter(Boolean).join(" · ");
    $("pr-c-paper").value = r.bulto.carrier_tracking_ref || "";
    $("pr-c-bultos").value = r.bulto.number_of_packages || "";
    $("pr-c-peso").value = r.bulto.shipping_weight ? fmtNum(r.bulto.shipping_weight) : "";
    $("pr-c-contenedor").value = "";
    pr.cargaDocs = r.documentos || {};
    pr.docsMod = { albaran: pr.fotoMod || null, di: null };
    pintarDocs("pr-c-docs", pr.cargaDocs, pr.docsMod, false);
    $("pr-completar").hidden = false;
  }
}
$("pr-completar").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  clearError();
  const b = bultoActual, cambios = {};
  const paper = limpiaPlaca(val("pr-c-paper"));
  if (paper && paper !== (b.carrier_tracking_ref || "")) cambios.codigo_paper = paper;
  const balas = val("pr-c-bultos") ? parseNum(val("pr-c-bultos")) : null;
  if (balas !== null && (Number.isNaN(balas) || !Number.isInteger(balas))) return showError("Revisa las balas.");
  if (balas !== null && balas !== b.number_of_packages) cambios.bultos = balas;
  const peso = val("pr-c-peso") ? parseNum(val("pr-c-peso")) : null;
  if (peso !== null && (Number.isNaN(peso) || peso <= 0)) return showError("Revisa el peso.");
  if (peso !== null && peso !== b.shipping_weight) cambios.peso_kg = peso;
  if (paper && !/^S\d{12}$/.test(paper)) return showError("El código de carga Paper es una S y 12 cifras.");
  if (val("pr-c-contenedor")) cambios.contenedor = limpiaPlaca(val("pr-c-contenedor"));
  const docs = pr.docsMod || {};
  if (!Object.keys(cambios).length && !docs.albaran && !docs.di) return showError("No has cambiado nada.");
  if (tamañoEnvio(docs.albaran, docs.di) > MAX_ENVIO_B64) return showError("Los documentos pesan demasiado juntos. Guárdalos de uno en uno.");
  busy("Guardando…");
  try {
    const r = await post("/api/pr/actualizar", { bulto_id: b.id, cambios, foto: docs.albaran || null, di: docs.di || null });
    pr.fotoMod = null;
    if (!r.simulado) {
      if (docs.albaran) pr.cargaDocs.albaran = true;
      if (docs.di) pr.cargaDocs.di = true;
    }
    pr.docsMod = { albaran: null, di: null };
    pintarDocs("pr-c-docs", pr.cargaDocs, pr.docsMod, false);
    $("pr-completar-ok").textContent = r.simulado ? "Modo de prueba: no se ha guardado nada." :
      `Guardado en ${r.bulto}: ${r.cambiado.join(", ")}.` + (r.pdf ? " La orden de transporte se ha regenerado." : "") +
      (r.aviso_pdf ? " " + r.aviso_pdf : "");
    $("pr-completar-ok").hidden = false;
    Object.assign(b, { carrier_tracking_ref: cambios.codigo_paper ?? b.carrier_tracking_ref,
      number_of_packages: cambios.bultos ?? b.number_of_packages, shipping_weight: cambios.peso_kg ?? b.shipping_weight });
  } catch (e) { showError(e.message); } finally { busy(null); }
});

// ---------- oficina: composición del tren ----------
let composicion = null;
$("tren-otra").addEventListener("click", () => { $("tren-paso1").hidden = false; $("tren-paso2").hidden = true; });
$("tren-archivo").addEventListener("change", async (ev) => {
  const files = [...(ev.target.files || [])].slice(0, 4);
  ev.target.value = "";
  if (!files.length) return;
  clearError();
  busy("Leyendo el listado del tren…");
  try {
    const archivos = [];
    for (const f of files) archivos.push(await reducir(f));
    const [t, v] = await Promise.all([post("/api/pr/leer-tren", { archivos }), api("/api/pr/viajes").catch(() => ({}))]);
    if (!t.cajas.length) throw new Error("No se han leído cajas en el listado. Prueba con el PDF o con otra foto.");
    composicion = t;
    $("tren-num").value = v.siguiente_tren || "";
    $("tren-convoy").value = t.numero_tren || "";
    $("tren-salida-nuevo").value = "";
    $("tren-fecha").value = t.fecha || new Date().toISOString().slice(0, 10);
    $("tren-avisos").replaceChildren(...(t.avisos || []).map((a) => h("div", { class: "banner warn" }, a)));
    $("tren-cajas").replaceChildren(...t.cajas.map((c) => h("div", { class: "fila" },
      h("span", { class: "code" }, c.segunda ? "“" : `Vagón ${c.orden} · ${c.vagon}`),
      h("b", {}, c.caja_movil), h("span", { class: "code" }, c.tara_kg ? `tara ${fmtNum(c.tara_kg)}` : "tara ¿?"))));
    $("tren-paso1").hidden = true; $("tren-paso2").hidden = false;
  } catch (e) { showError(e.message); } finally { busy(null); }
});
$("tren-guardar").addEventListener("click", () => {
  clearError();
  const num = parseNum(val("tren-num"));
  if (!Number.isInteger(num) || num <= 0) return showError("Pon el número de tren.");
  if (!val("tren-fecha")) return showError("Pon la fecha del tren.");
  state.onConfirm = () => guardarComposicion(num);
  $("confirm-txt").textContent = `Se guardará el tren ${num} con ${composicion.cajas.length} cajas para que el almacén asigne las cargas.`;
  $("confirm").hidden = false;
  $("btn-no").focus();
});
async function guardarComposicion(num, confirmado = false) {
  $("confirm").hidden = true;
  busy("Guardando el tren…");
  try {
    let r;
    try {
      r = await post("/api/pr/tren/composicion", { tren: num, convoy: val("tren-convoy"), convoy_salida: val("tren-salida-nuevo"), fecha: val("tren-fecha"), cajas: composicion.cajas, confirmado });
    } catch (e) {
      if (e.code !== "tren_repetido") throw e;
      busy(null);   // composición repetida: se enseña el aviso y hay que confirmar otra vez
      state.onConfirm = () => guardarComposicion(num, true);
      $("confirm-q").textContent = "Composición repetida";
      $("confirm-txt").textContent = e.message;
      $("confirm").hidden = false;
      $("btn-no").focus();
      return;
    }
    const mark = h("div", { class: "done-mark" });
    mark.innerHTML = CHECK_SVG;
    $("tren-hecho-cuerpo").replaceChildren(r.simulado ? h("div", { class: "banner info" }, "Modo de prueba: no se ha guardado nada.") : mark,
      h("p", {}, `Tren ${num} guardado (${composicion.cajas.length === 1 ? "1 caja" : composicion.cajas.length + " cajas"}). El almacén ya puede asignar las cargas.`),
      r.simulado ? null : h("p", { class: "hint" }, r.enviado ? `Guardada en SharePoint en ${r.excel} (hoja COMPOSICION).` :
        "No se ha podido guardar la Excel en SharePoint (el envío automático no está configurado o ha fallado)."),
      r.mantenidas ? h("p", {}, `Se mantienen las ${r.mantenidas} cargas que ya estaban asignadas a este tren.`) : null,
      r.a_stock && r.a_stock.length ? h("div", { class: "banner warn" },
        `Vuelven a stock porque su caja ya no está en el tren: ${r.a_stock.join(", ")}.`) : null);
    $("tren-paso2").hidden = true; $("tren-hecho").hidden = false;
  } catch (e) { showError(e.message); } finally { busy(null); if ($("confirm").hidden) state.onConfirm = null; }
}
$("tren-ir-asignar").addEventListener("click", () => abrirAlmacen(true));

// ---------- asignar cargas a cajas (almacén; también la oficina) ----------
const alm = { estado: null, oficina: false };
const fechaEs = (f) => (f || "").split("-").reverse().join("-");
const textoCaja = (c) => `${c.caja_movil} - ${c.vagon}`;
const textoCarga = (g) => [g.codigo_paper || `sin código (albarán ${g.albaran || "?"})`, g.bultos != null ? g.bultos : "¿?",
  g.peso_kg ? fmtNum(g.peso_kg) + " kg" : "¿? kg"].join(" - ") + (g.faltan_docs && g.faltan_docs.length ? ` · falta ${g.faltan_docs.join(" y ")}` : "");

// ---------- oficina: cargas con datos o documentos pendientes ----------
$("of-pendientes").addEventListener("click", () => { go("pr-pendientes"); cargarPendientes(); });
$("pend-recargar").addEventListener("click", cargarPendientes);
async function cargarPendientes() {
  clearError();
  busy("Buscando cargas pendientes…");
  try {
    const r = await api("/api/pr/pendientes");
    const n = r.pendientes.length;
    $("pend-cuenta").textContent = n ? (n === 1 ? "1 carga tiene algo pendiente." : `${n} cargas tienen algo pendiente.`)
      : "Todas las cargas tienen sus datos y documentos.";
    $("pend-lista").replaceChildren(...r.pendientes.map((p) => h("div", { class: "fila" },
      h("span", {}, h("b", {}, `Albarán ${p.albaran || "—"}`), ` · ${p.lugar || ""}`, h("br"),
        h("span", { class: "code" }, [fechaEs(p.fecha), p.codigo_paper, p.estado].filter(Boolean).join(" · ")), h("br"),
        h("span", { class: "falta-txt" }, "Falta: " + p.faltan.join(", "))),
      h("button", { type: "button", class: "btn secondary mini", onclick: () => completarDesde(p) }, "Completar"))));
  } catch (e) { showError(e.message); } finally { busy(null); }
}
function completarDesde(p) {
  pr.oficina = true;
  $("pr-completar").hidden = true; $("pr-completar-ok").hidden = true; $("pr-m-avisos").replaceChildren();
  $("pr-buscar").value = p.albaran || p.bulto || "";
  go("pr-completar");
  $("pr-buscar-form").requestSubmit();
}

async function abrirAlmacen(desdeOficina) {
  alm.oficina = desdeOficina;
  $("alm-enviar").hidden = true;   // lo decide pintarAlmacen (solo oficina y con el tren sin terminar)
  $("alm-descargas").replaceChildren();
  go("pr-almacen");
  revisarSharePoint("sp-aviso-almacen");
  await cargarAlmacen();
}
$("alm-volver").addEventListener("click", () => go(alm.oficina ? "pr-oficina" : "menu"));
$("alm-recargar").addEventListener("click", cargarAlmacen);

async function cargarAlmacen() {
  clearError();
  busy("Cargando el tren…");
  try { pintarAlmacen(await api("/api/pr/tren/actual")); }
  catch (e) { alm.estado = null; $("alm-tren").textContent = e.message; $("alm-form").hidden = true; $("alm-hechas").replaceChildren(); }
  finally { busy(null); }
}

function pintarAlmacen(e) {
  alm.estado = e;
  const fin = !!e.terminado;   // tren terminado: solo se mira; la oficina puede «Modificar el tren»
  $("alm-form").hidden = fin;
  $("alm-cerrar").hidden = true;
  $("alm-enviar").hidden = !alm.oficina || fin;
  $("alm-reabrir").hidden = !alm.oficina || !fin;
  $("alm-rehacer").hidden = !alm.oficina;
  const convoy = e.convoy_salida || e.convoy;
  $("alm-tren").textContent = (fin ? `El tren ${e.tren} de fecha ${fechaEs(e.fecha)}` + (convoy ? ` (convoy ${convoy})` : "") +
      " está TERMINADO: las Excel ya se enviaron." + (alm.oficina ? "" : " Espera a que la oficina cargue la composición del siguiente tren.")
    : `Está cargado el tren ${e.tren} de fecha ${fechaEs(e.fecha)}` + (convoy ? ` (convoy ${convoy})` : "") + ".");
  const libres = e.cajas.filter((c) => !c.carga && !c.vacia), llenas = e.cajas.filter((c) => c.carga || c.vacia);
  $("alm-caja").replaceChildren(h("option", { value: "" }, libres.length ? "— Elige la caja —" : "— No quedan cajas libres —"),
    ...libres.map((c) => h("option", { value: c.caja_movil }, textoCaja(c))));
  $("alm-carga").replaceChildren(h("option", { value: "" }, "— Elige la carga —"),
    ...e.stock.map((g) => h("option", { value: g.bulto_id }, textoCarga(g))),
    h("option", { value: "vacia" }, "Caja vacía"));
  const vacias = e.cajas.filter((c) => c.vacia).length;
  $("alm-cuenta").textContent = `${llenas.length - vacias} de ${e.cajas.length} cajas cargadas` + (vacias ? ` · ${vacias} ${vacias === 1 ? "vacía" : "vacías"}` : "") +
    ` · ${libres.length} sin asignar · ` +
    (e.stock.length === 1 ? "1 carga en stock." : `${e.stock.length} cargas en stock.`);
  $("alm-hechas-titulo").hidden = !llenas.length;
  $("alm-orden-hint").hidden = !llenas.length;
  const grupos = e.grupos || [];
  $("alm-hechas").replaceChildren(...grupos.map((g, i) => {
    const filas = [];
    g.cajas.forEach((c, j) => {
      filas.push(h("div", { class: "fila" },
        h("span", {}, h("b", {}, c.caja_movil), h("br"),
          c.carga ? h("span", { class: "code" }, textoCarga(c.carga))
            : h("span", { class: "hint" }, c.vacia ? "Caja vacía" : "Sin asignar todavía"),
          c.observaciones ? h("br") : null, c.observaciones ? h("span", { class: "nota" }, "⚠ " + c.observaciones) : null),
        fin ? null : h("span", { class: "vagon-mover" },
          h("button", { type: "button", class: "btn ghost mini", onclick: (ev) => editarCaja(c, ev.target.closest(".fila")) }, "Modificar"),
          c.carga || c.vacia ? h("button", { type: "button", class: "btn ghost quitar", onclick: () => quitarCarga(c) }, "Quitar") : null)));
      if (j < g.cajas.length - 1 && !fin) {
        filas.push(h("div", { class: "fila intercambio" },
          h("span", {}),
          h("button", { type: "button", class: "btn ghost mini intercambio-btn", title: "Intercambiar estas dos cajas", onclick: () => intercambiarCajas(c.caja_movil, "bajar") }, "⇅")));
      }
    });
    return h("div", { class: "vagon" },
      h("div", { class: "vagon-cab" },
        h("span", {}, h("b", {}, `${i + 1}`), ` · Vagón ${g.vagon}`),
        fin ? null : h("span", { class: "vagon-mover" },
          h("button", { type: "button", class: "btn ghost mini", title: "Subir (hacia la locomotora)", "aria-label": `Subir el vagón ${g.vagon}`,
            disabled: i === 0 ? "" : null, onclick: () => moverVagon(g.vagon, "subir") }, "▲"),
          h("button", { type: "button", class: "btn ghost mini", title: "Bajar (hacia la cola)", "aria-label": `Bajar el vagón ${g.vagon}`,
            disabled: i === grupos.length - 1 ? "" : null, onclick: () => moverVagon(g.vagon, "bajar") }, "▼"))),
      ...filas);
  }));
}

async function moverVagon(vagon, hacia) {
  clearError();
  busy("Cambiando el orden…");
  try { const r = await post("/api/pr/tren/mover", { vagon, hacia }); if (r.simulado) showError("Modo de prueba: no se ha guardado nada."); else pintarAlmacen(r); }
  catch (e) { showError(e.message); } finally { busy(null); }
}

async function intercambiarCajas(caja_movil, hacia) {
  clearError();
  busy("Intercambiando cajas…");
  try { const r = await post("/api/pr/tren/intercambiar", { caja_movil, hacia }); if (r.simulado) showError("Modo de prueba: no se ha guardado nada."); else pintarAlmacen(r); }
  catch (e) { showError(e.message); } finally { busy(null); }
}
async function intercambiarCajasComp(vagon, caja_movil) {
  clearError();
  busy("Intercambiando cajas…");
  try { const r = await post("/api/pr/tren/intercambiar", { caja_movil, hacia: "bajar" }); if (r.simulado) showError("Modo de prueba: no se ha guardado nada."); else pintarComposicion(r); }
  catch (e) { showError(e.message); } finally { busy(null); }
}

// Corregir el nombre de la caja móvil o el número del vagón (el vagón cambia para todas sus cajas).
function editarCaja(c, donde) {
  document.querySelectorAll(".panel-editar").forEach((x) => x.remove());   // solo los paneles de «Modificar» (no el de cerrar el tren)
  const caja = h("input", { type: "text", value: c.caja_movil, autocapitalize: "characters", autocomplete: "off", spellcheck: "false", "aria-label": "Caja móvil" });
  const vagon = h("input", { type: "text", value: c.vagon, inputmode: "numeric", autocomplete: "off", "aria-label": "Vagón" });
  const obs = h("textarea", { maxlength: "300", "aria-label": "Observaciones", placeholder: "Problemas en la carga de esta caja" });
  obs.value = c.observaciones || "";
  const conCarga = !!(c.carga || c.vacia);   // las observaciones son de la carga de la caja
  const panel = h("form", { class: "editar-caja panel-editar", novalidate: "" },
    h("div", { class: "field" }, h("label", {}, "Caja móvil"), caja),
    h("div", { class: "field" }, h("label", {}, "Vagón (12 cifras; cambia para todas sus cajas)"), vagon),
    conCarga ? h("div", { class: "field" }, h("label", {}, "Observaciones"), obs) : null,
    h("div", { class: "row2" },
      h("button", { type: "submit", class: "btn primary small" }, "Guardar"),
      h("button", { type: "button", class: "btn ghost small", onclick: () => panel.remove() }, "Cancelar")));
  panel.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    clearError();
    const nuevaCaja = caja.value.replace(/[\s-]/g, "").toUpperCase(), nuevoVagon = vagon.value.replace(/\D/g, "");
    const cambios = { caja_movil: c.caja_movil, nueva_caja: nuevaCaja !== c.caja_movil ? nuevaCaja : "",
      nuevo_vagon: nuevoVagon !== c.vagon ? nuevoVagon : "" };
    if (conCarga && obs.value.trim() !== (c.observaciones || "")) cambios.observaciones = obs.value.trim();
    if (!cambios.nueva_caja && !cambios.nuevo_vagon && cambios.observaciones === undefined) return panel.remove();
    if (!nuevaCaja) return showError("Escribe la caja móvil.");
    if (cambios.nuevo_vagon && cambios.nuevo_vagon.length !== 12) return showError("El vagón tiene que tener 12 cifras.");
    busy("Guardando…");
    try { const r = await post("/api/pr/tren/editar", cambios); if (r.simulado) showError("Modo de prueba: no se ha guardado nada."); else pintarAlmacen(r); }
    catch (e) { showError(e.message); } finally { busy(null); }
  });
  (donde || $("alm-form")).after(panel);
  caja.focus();
}
$("alm-editar").addEventListener("click", () => {
  const c = alm.estado && alm.estado.cajas.find((x) => x.caja_movil === $("alm-caja").value);
  if (!c) return showError("Elige primero en la lista la caja que quieres modificar.");
  editarCaja(c, $("alm-form"));
});

$("alm-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  clearError();
  const caja = $("alm-caja").value, vacia = $("alm-carga").value === "vacia", carga = vacia ? 0 : Number($("alm-carga").value);
  if (!caja) return showError("Elige la caja móvil.");
  if (!carga && !vacia) return showError("Elige la carga (o «Caja vacía»).");
  busy("Guardando…");
  try {
    const r = await post("/api/pr/tren/asignar", { bulto_id: carga, caja_movil: caja, vacia, observaciones: $("alm-obs").value.trim() });
    if (r.simulado) showError("Modo de prueba: no se ha guardado nada."); else { $("alm-obs").value = ""; pintarAlmacen(r); }
  } catch (e) { showError(e.message); await cargarAlmacen(); } finally { busy(null); }
});

async function quitarCarga(c) {
  state.onConfirm = async () => {
    $("confirm").hidden = true;
    busy("Quitando…");
    try {
      const r = await post("/api/pr/tren/quitar", c.carga ? { bulto_id: c.carga.bulto_id, caja_movil: c.caja_movil } : { caja_movil: c.caja_movil, vacia: true });
      if (!r.simulado) pintarAlmacen(r);
    } catch (e) { showError(e.message); } finally { busy(null); state.onConfirm = null; }
  };
  $("confirm-txt").textContent = c.carga ? `La carga ${textoCarga(c.carga)} sale de la caja ${c.caja_movil} y vuelve a stock.`
    : `La caja ${c.caja_movil} deja de estar marcada como vacía.`;
  $("confirm").hidden = false;
  $("btn-no").focus();
}

// Al cerrar el tren se confirma (o se corrige) el nº de convoy de salida, que no es el de entrada del listado.
$("alm-enviar").addEventListener("click", () => {
  clearError();
  const e = alm.estado;
  if (!e) return showError("No hay ningún tren cargado.");
  $("alm-cerrar-txt").textContent = `Tren ${e.tren} de fecha ${fechaEs(e.fecha)}` + (e.convoy ? ` · convoy de entrada ${e.convoy}` : "") +
    ". Se generarán las dos Excel, se guardarán en SharePoint y se enviarán por correo.";
  $("alm-cerrar-convoy").value = e.convoy_salida || e.convoy || "";
  $("alm-cerrar").hidden = false;
  $("alm-cerrar-convoy").focus();
  $("alm-cerrar").scrollIntoView({ block: "center" });
});
$("alm-cerrar-no").addEventListener("click", () => { $("alm-cerrar").hidden = true; });
$("alm-rehacer").addEventListener("click", async () => {
  clearError();
  busy("Rehaciendo la Excel y los documentos del tren…");
  try {
    const r = await post("/api/pr/tren/rehacer", {});
    if (r.simulado) showError("Modo de prueba: no se ha guardado nada.");
    else { pintarAlmacen(r); $("alm-descargas").replaceChildren(h("div", { class: "banner info" }, "Excel del tren y documentos de sus cargas puestos al día en SharePoint.")); }
  } catch (e) { showError(e.message); } finally { busy(null); }
});
// Oficina: un tren terminado se puede volver a abrir para corregirlo (hasta que se cargue la composición del siguiente).
$("alm-reabrir").addEventListener("click", async () => {
  clearError();
  busy("Abriendo el tren…");
  try { const r = await post("/api/pr/tren/reabrir", {}); if (r.simulado) showError("Modo de prueba: no se ha guardado nada."); else pintarAlmacen(r); }
  catch (e) { showError(e.message); } finally { busy(null); }
});
$("alm-cerrar").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  clearError();
  const convoy = $("alm-cerrar-convoy").value.trim();
  if (!convoy) return showError("Escribe el nº de convoy de salida.");
  if (convoy !== (alm.estado.convoy_salida || "")) {
    busy("Guardando el convoy de salida…");
    try { const r = await post("/api/pr/tren/salida", { convoy_salida: convoy }); if (!r.simulado) pintarAlmacen(r); }
    catch (e) { busy(null); return showError(e.message); }
    busy(null);
  }
  $("alm-cerrar").hidden = true;
  enviarTren();
});
async function enviarTren() {
  $("confirm").hidden = true;
  busy("Preparando las Excel…");
  try {
    const r = await post("/api/pr/tren/enviar", {});
    $("alm-descargas").replaceChildren(
      h("div", { class: "banner info" }, `Tren ${r.tren}: ${r.cargas} cargas, ${r.en_stock} en stock. ` +
        (r.enviado ? "Excel guardadas en SharePoint y enviadas por correo." : "Descárgalas aquí (el envío automático no está configurado o ha fallado).")),
      ...r.archivos.map((a) => h("button", { class: "btn secondary", onclick: () => {
        const bytes = Uint8Array.from(atob(a.b64), (ch) => ch.charCodeAt(0));
        const url = URL.createObjectURL(new Blob([bytes], { type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" }));
        const link = h("a", { href: url, download: a.nombre });
        document.body.append(link); link.click(); link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 60000);
      } }, "Descargar " + a.nombre)));
    if (!r.simulado) { try { pintarAlmacen(await api("/api/pr/tren/actual")); } catch { /* se ve al recargar */ } }
  } catch (e) { showError(e.message); } finally { busy(null); state.onConfirm = null; }
}

// ---------- oficina: bobinas de un convoy (captura de «SAICA - Detalle convoy») ----------
let bobinas = null;
const descargarXlsx = (a) => {
  const bytes = Uint8Array.from(atob(a.b64), (ch) => ch.charCodeAt(0));
  const url = URL.createObjectURL(new Blob([bytes], { type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" }));
  const link = h("a", { href: url, download: a.nombre });
  document.body.append(link); link.click(); link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
};
const bobPaso = (n) => { $("bob-paso1").hidden = n !== 1; $("bob-paso2").hidden = n !== 2; };
$("of-bobinas").addEventListener("click", () => { bobPaso(1); go("pr-bobinas"); });
$("bob-otra").addEventListener("click", () => bobPaso(1));
$("bob-archivo").addEventListener("change", async (ev) => {
  const files = [...(ev.target.files || [])].slice(0, 4);
  ev.target.value = "";
  if (!files.length) return;
  clearError();
  busy("Leyendo las bobinas del convoy…");
  try {
    const archivos = [];
    for (const f of files) archivos.push(await reducirBobinas(f));
    const r = await post("/api/pr/bobinas/leer", { archivos });
    bobinas = r;
    $("bob-titulo").textContent = `Convoy ${r.convoy || "¿?"} · ${r.centro || ""} → ${r.destino || ""} · llegada ${fechaEs(r.fecha_llegada)} · ` +
      `${r.cajas.length} cajas · ${r.total} bobinas · ${r.clases.length} clases`;
    $("bob-avisos").replaceChildren(...(r.avisos.length ? r.avisos.map((a) => h("div", { class: "banner warn" }, a))
      : [h("div", { class: "banner info" }, "Cada caja cuadra con su número de bobinas.")]));
    $("bob-tabla").replaceChildren(
      h("thead", {}, h("tr", {}, ...["Tipo", "Gramaje", "Diám.", "Altura", "Bobinas"].map((t) => h("th", {}, t)))),
      h("tbody", {}, ...r.clases.map((c) => h("tr", {}, h("td", {}, c.tipo), h("td", {}, String(c.gramaje)),
        h("td", {}, String(c.diametro)), h("td", {}, String(c.altura)), h("td", {}, String(c.bobinas))))),
      h("tfoot", {}, h("tr", {}, h("td", {}, "Total"), h("td"), h("td"), h("td"), h("td", {}, String(r.total)))));
    $("bob-tipos").textContent = "Por tipo: " + r.por_tipo.map(([t, n]) => `${t} ${n}`).join(" · ");
    $("bob-hecho").replaceChildren();
    $("bob-enviar").disabled = false;
    bobPaso(2);
  } catch (e) { showError(e.message); } finally { busy(null); }
});
// La captura tiene letra pequeña: se reduce menos que la foto de un albarán.
async function reducirBobinas(file) {
  if (file.type === "application/pdf" || file.size < 3_000_000) {
    return { archivo_b64: await leerArchivo(file), tipo: file.type || "image/jpeg" };
  }
  try {
    const bmp = await createImageBitmap(file, { imageOrientation: "from-image" });
    const k = Math.min(1, 2400 / Math.max(bmp.width, bmp.height));
    const c = document.createElement("canvas");
    c.width = Math.round(bmp.width * k); c.height = Math.round(bmp.height * k);
    c.getContext("2d").drawImage(bmp, 0, 0, c.width, c.height);
    const blob = await new Promise((ok) => c.toBlob(ok, "image/jpeg", 0.88));
    return { archivo_b64: await leerArchivo(blob), tipo: "image/jpeg" };
  } catch { return reducir(file); }
}
$("bob-enviar").addEventListener("click", async () => {
  if (!bobinas) return;
  clearError();
  busy("Preparando la Excel…");
  try {
    const { clases, por_tipo, total, ...convoy } = bobinas;
    const r = await post("/api/pr/bobinas/enviar", convoy);
    $("bob-enviar").disabled = !r.simulado && r.enviado;
    $("bob-hecho").replaceChildren(
      h("div", { class: "banner info" }, r.simulado ? "Modo de prueba: no se ha enviado el correo." :
        r.enviado ? `Excel enviada por correo a ${r.para}.` : "No se ha podido enviar el correo (el envío automático no está configurado o ha fallado). Descárgala aquí."),
      ...r.archivos.map((a) => h("button", { class: "btn secondary", onclick: () => descargarXlsx(a) }, "Descargar " + a.nombre)));
  } catch (e) { showError(e.message); } finally { busy(null); }
});

// ---------- oficina: viaje de bobinas (Lista de Carga → línea del pedido «BOBINAS {MES}»), en una sola pantalla ----------
const bv = { foto: null, destinos: [] };
const bvCampos = ["documento", "destino", "fecha", "bobinas", "peso", "tractora", "remolque"];
function bvReiniciar() {
  bv.foto = null;
  $("bv-form").hidden = true; $("bv-subir").hidden = false;
  $("bv-hecho").replaceChildren(); $("bv-avisos").replaceChildren();
  $("bv-confirmar").disabled = false;
  bvCampos.forEach((c) => { $("bv-" + c).disabled = false; });
}
$("of-bobviaje").addEventListener("click", () => { bvReiniciar(); go("pr-bobviaje"); });
$("bv-otra").addEventListener("click", bvReiniciar);
const bvTn = () => { const kg = Number($("bv-peso").value) || 0; $("bv-tn").textContent = kg ? `${(kg / 1000).toFixed(3).replace(".", ",")} t en la línea del pedido` : ""; };
$("bv-peso").addEventListener("input", bvTn);
function bvVehiculo(v) {
  if (!v) { $("bv-vehiculo").textContent = "Las matrículas se comprueban en Flota al guardar."; return; }
  const t = v.tractora, r = v.remolque, txt = [];
  if (!t.existe) txt.push(`La tractora ${t.matricula || "(vacía)"} no está en Flota` + (t.parecidas.length ? ` (¿${t.parecidas.join(", ")}?)` : "") + ".");
  else txt.push(v.propio ? `Camión propio · conductor ${v.colaborador || "sin asignar"} · coste = 85 % de la venta, sin proveedor.`
    : `Subcontrata · ${v.colaborador || "sin transportista en Flota"} · coste de su último viaje.`);
  if (r.matricula && !r.existe) txt.push(`El remolque ${r.matricula} no está en Flota` + (r.parecidas.length ? ` (¿${r.parecidas.join(", ")}?)` : "") + ".");
  $("bv-vehiculo").textContent = txt.join(" ");
}
async function bvComprobar() {
  const q = new URLSearchParams({ tractora: $("bv-tractora").value.trim(), remolque: $("bv-remolque").value.trim() });
  try { bvVehiculo(await post("/api/pr/comprobar-vehiculos?" + q, {})); } catch { bvVehiculo(null); }
}
$("bv-tractora").addEventListener("change", bvComprobar);
$("bv-remolque").addEventListener("change", bvComprobar);
$("bv-archivo").addEventListener("change", async (ev) => {
  const f = (ev.target.files || [])[0];
  ev.target.value = "";
  if (!f) return;
  clearError();
  busy("Leyendo la Lista de Carga…");
  try {
    bv.foto = await reducirBobinas(f);
    const r = await post("/api/pr/bobinas/leer-lista", bv.foto);
    const v = r.viaje;
    bv.destinos = r.destinos;
    $("bv-destino").replaceChildren(h("option", { value: "" }, "— elige el destino —"),
      ...r.destinos.map((d) => h("option", { value: d.clave }, d.nombre)));
    $("bv-destino").value = v.destino || "";
    $("bv-lugar").textContent = v.lugar_entrega ? `En el documento: «${v.lugar_entrega}»` : "No se ha leído el lugar de entrega.";
    $("bv-documento").value = v.documento || "";
    $("bv-fecha").value = v.fecha || "";
    $("bv-bobinas").value = v.bobinas ?? "";
    $("bv-peso").value = v.peso_kg ?? "";
    $("bv-tractora").value = v.tractora || "";
    $("bv-remolque").value = v.remolque || "";
    bvTn();
    $("bv-archivo-nombre").textContent = `Archivo: ${f.name}` + (v.transportista ? ` · transportista en el documento: ${v.transportista}` : "");
    const avisos = [];
    if (r.duplicado) avisos.push(h("div", { class: "banner warn" }, `La Lista de Carga ${v.documento} ya está registrada en Odoo: al confirmar no se repite.`));
    if (!v.destino) avisos.push(h("div", { class: "banner warn" }, "No reconozco el lugar de entrega: elige el destino."));
    (r.dudas || []).forEach((d) => avisos.push(h("div", { class: "banner warn" }, "Duda al leer: " + d)));
    if (!avisos.length) avisos.push(h("div", { class: "banner info" }, "Revisa los datos y confirma."));
    $("bv-avisos").replaceChildren(...avisos);
    bvVehiculo(r.vehiculos);
    $("bv-hecho").replaceChildren();
    $("bv-subir").hidden = true; $("bv-form").hidden = false;
  } catch (e) { showError(e.message); } finally { busy(null); }
});
$("bv-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  clearError();
  const viaje = { documento: $("bv-documento").value.trim(), destino: $("bv-destino").value, fecha: $("bv-fecha").value,
    bobinas: Number($("bv-bobinas").value) || 0, peso_kg: Number($("bv-peso").value) || 0,
    tractora: $("bv-tractora").value.trim(), remolque: $("bv-remolque").value.trim() };
  const falta = [["documento", "el Nº de la Lista de Carga"], ["destino", "el destino"], ["fecha", "la fecha"], ["peso_kg", "el peso"],
    ["tractora", "la tractora"]].filter(([k]) => !viaje[k]).map(([, t]) => t);
  if (falta.length) { showError("Falta " + falta.join(", ") + "."); return; }
  busy("Guardando en Odoo…");
  try {
    const r = await post("/api/pr/bobinas/registrar", { viaje, foto: bv.foto });
    const eur = (n) => Number(n || 0).toLocaleString("es-ES", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + " €";
    $("bv-confirmar").disabled = true;
    bvCampos.forEach((c) => { $("bv-" + c).disabled = true; });
    $("bv-hecho").replaceChildren(
      r.simulado ? h("div", { class: "banner info" }, `Modo de prueba: no se ha guardado. Iría al pedido ${r.pedido || "nuevo del mes"}.`)
        : r.duplicado ? h("div", { class: "banner warn" }, `Ya estaba registrada (bulto ${r.bulto}). No se ha repetido.`)
        : h("div", { class: "banner info" }, `Guardado en el pedido ${r.pedido}${r.pedido_nuevo ? " (nuevo, en borrador)" : ""}: ` +
            `${r.destino} · ${String(r.toneladas).replace(".", ",")} t a ${eur(r.precio)}/t · coste ${eur(r.coste)}` +
            `${r.propio ? " (camión propio, 85 %)" : ""} · bulto ${r.bulto}.`),
      h("button", { class: "btn primary", onclick: bvReiniciar }, "Registrar otra Lista de Carga"));
  } catch (e) { showError(e.message); } finally { busy(null); }
});

// Accesos directos: …/#almacen abre la asignación de cajas; …/#oficina el menú de oficina.
function accesoDirecto() {
  if (APP !== "oficina") return;
  if (location.hash === "#almacen") abrirAlmacen(false);
  else if (location.hash === "#oficina") go("pr-oficina");
}
window.addEventListener("load", accesoDirecto);
window.addEventListener("codigo-ok", () => { if (currentScreen === "pr-almacen") cargarAlmacen(); });
window.addEventListener("hashchange", accesoDirecto);


// ---------- oficina: sacar de stock las cargas que ya se fueron en un tren anterior (y deshacerlo) ----------
const prStk = { stock: [], fuera: [], marcadas: new Set() };
$("of-stock").addEventListener("click", () => { go("pr-stock"); cargarStockPR(); });
$("stk-recargar").addEventListener("click", cargarStockPR);
async function cargarStockPR() {
  clearError();
  busy("Cargando el stock…");
  try { pintarStockPR(await api("/api/pr/stock")); } catch (e) { showError(e.message); } finally { busy(null); }
}
const textoStockPR = (v) => [fechaEs(v.fecha), v.albaran ? `albarán ${v.albaran}` : null, v.codigo_paper, v.lugar, v.colaborador || v.tractora]
  .filter(Boolean).join(" · ");
function pintarStockPR(r) {
  prStk.stock = r.stock || []; prStk.fuera = r.fuera || [];
  prStk.marcadas = new Set([...prStk.marcadas].filter((id) => prStk.stock.some((v) => v.bulto_id === id)));
  const n = prStk.stock.length, f = prStk.fuera.length;
  $("stk-cuenta").textContent = `${n} ${n === 1 ? "carga" : "cargas"} en stock · ${f} ${f === 1 ? "sacada" : "sacadas"} de stock.`;
  $("stk-lista").replaceChildren(...prStk.stock.map((v) => {
    const caja = h("input", { type: "checkbox", id: `stk-${v.bulto_id}`, class: "stk-check" });
    caja.checked = prStk.marcadas.has(v.bulto_id);
    caja.addEventListener("change", () => { caja.checked ? prStk.marcadas.add(v.bulto_id) : prStk.marcadas.delete(v.bulto_id); contarStockPR(); });
    return h("label", { class: "fila stk-fila", for: caja.id }, caja,
      h("span", {}, h("b", {}, v.bulto || ""), h("br"), h("span", { class: "code" }, textoStockPR(v))));
  }));
  $("stk-fuera-titulo").hidden = $("stk-fuera-hint").hidden = !prStk.fuera.length;
  $("stk-fuera").replaceChildren(...prStk.fuera.map((v) => h("div", { class: "fila" },
    h("span", {}, h("b", {}, v.bulto || ""), h("br"), h("span", { class: "code" }, textoStockPR(v)), h("br"),
      h("span", { class: "hint" }, v.fuera_stock || "")),
    h("button", { type: "button", class: "btn ghost mini", onclick: () => devolverStockPR(v) }, "Devolver a stock"))));
  contarStockPR();
}
function contarStockPR() {
  const n = prStk.marcadas.size;
  $("stk-sacar").textContent = n ? `Sacar de stock las marcadas (${n})` : "Sacar de stock las marcadas";
  $("stk-sacar").disabled = !n;
}
function marcarStockPR(filtro) {
  prStk.stock.forEach((v) => { if (filtro(v)) prStk.marcadas.add(v.bulto_id); });
  pintarStockPR({ stock: prStk.stock, fuera: prStk.fuera });
}
$("stk-todas").addEventListener("click", () => marcarStockPR(() => true));
$("stk-ninguna").addEventListener("click", () => { prStk.marcadas.clear(); pintarStockPR({ stock: prStk.stock, fuera: prStk.fuera }); });
$("stk-marcar-hasta").addEventListener("click", () => {
  const hasta = $("stk-hasta").value;
  if (!hasta) return showError("Elige el día.");
  marcarStockPR((v) => (v.fecha || "") <= hasta);
});
$("stk-sacar").addEventListener("click", () => {
  const n = prStk.marcadas.size;
  if (!n) return;
  clearError();
  state.onConfirm = async () => {
    $("confirm").hidden = true;
    busy("Sacando de stock…");
    try {
      const r = await post("/api/pr/stock/sacar", { bulto_ids: [...prStk.marcadas] });
      if (r.simulado) showError("Modo de prueba: no se ha guardado nada.");
      else { prStk.marcadas.clear(); pintarStockPR(r); }
    } catch (e) { showError(e.message); } finally { busy(null); state.onConfirm = null; }
  };
  $("confirm-txt").textContent = `${n === 1 ? "1 carga deja" : n + " cargas dejan"} de estar en stock (se fueron en un tren anterior). ` +
    "En Odoo no se borra nada y se puede deshacer.";
  $("confirm").hidden = false;
  $("btn-no").focus();
});
async function devolverStockPR(v) {
  clearError();
  busy("Devolviendo a stock…");
  try {
    const r = await post("/api/pr/stock/devolver", { bulto_ids: [v.bulto_id] });
    if (r.simulado) showError("Modo de prueba: no se ha guardado nada."); else pintarStockPR(r);
  } catch (e) { showError(e.message); } finally { busy(null); }
}


// ---------- aviso: una Excel no se ha podido actualizar en SharePoint (normalmente porque alguien la tenía abierta) ----------
async function revisarSharePoint(id) {
  const caja = $(id);
  if (!caja) return;
  let r;
  try { r = await api("/api/pr/avisos"); } catch { return; }   // el aviso nunca debe molestar al trabajo
  const avisos = r.avisos || [];
  caja.hidden = !avisos.length;
  if (!avisos.length) return caja.replaceChildren();
  const abierta = avisos.some((a) => a.bloqueada);
  caja.replaceChildren(h("div", { class: "banner warn" },
    h("b", {}, "⚠ No se ha podido actualizar en SharePoint:"),
    h("ul", {}, ...avisos.map((a) => h("li", {}, `${a.archivo.replace(/\.xlsx$/, "")} (${a.cuando})` + (a.bloqueada ? " — estaba abierta" : "")))),
    h("p", {}, abierta ? "Ciérrala en todos los ordenadores (sobre todo en el Excel de escritorio) y pulsa «Reintentar»."
      : "Pulsa «Reintentar». Si vuelve a fallar, avisa al responsable de la app."),
    h("button", { type: "button", class: "btn secondary small", onclick: () => reintentarSharePoint(id) }, "Reintentar")));
}
async function reintentarSharePoint(id) {
  clearError();
  busy("Volviendo a subir las Excel…");
  try {
    const r = await post("/api/pr/sharepoint/reintentar", {});
    if (r.simulado) return showError("Modo de prueba: no se ha guardado nada.");
    $(id).replaceChildren(h("div", { class: "banner info" }, "Enviado de nuevo. Compruebo en unos segundos si ya se ha podido actualizar…"));
    setTimeout(() => revisarSharePoint(id), 20000);
  } catch (e) { showError(e.message); } finally { busy(null); }
}
