/**
 * GAM bridge for the hosted Blockbench editor (GAM fork, see GAM-FORK.md).
 *
 * The wrapper page (frontend/blockbench-edit.html) embeds this editor and
 * puts a GAM_HOST object on its own window, read here as window.parent.GAM_HOST:
 *   loadDocument()            -> Promise<{text, name, filename} | null>
 *   saveDocument(text, name)  -> Promise<row>
 *   publishFinal(pngDataUrl) -> Promise<row>
 *   ops, executeOp            the editor MCP relay (see "editor MCP ops")
 * Nothing here talks HTTP: the wrapper owns the GAM session, checkout and
 * version trail. Documents are .bbmodel projects, game art is a rendered
 * preview PNG.
 */
Plugin.register('gam', {
	id: 'gam',
	title: 'GAM',
	author: 'Beacon Dark',
	description: 'Bridge to the Game Asset Manager host page',
	icon: 'fa-gamepad',
	version: '0.2.0',
	variant: 'both',

	onload() {
		function host() {
			try {
				return (window.parent && window.parent !== window)
					? window.parent.GAM_HOST || null : null;
			} catch (err) {
				return null;
			}
		}

		function quick(text) {
			Blockbench.showQuickMessage(text, 3000);
		}

		function fail(err) {
			Blockbench.showMessageBox({
				title: 'GAM',
				message: String((err && err.message) || err)
			});
		}

		/* ------------------------------------------------- editor MCP ops */
		/* The GAM host page (frontend/blockbench-edit.js) relays agent ops from
		 * GAM over /ws/editor and calls these through GAM_HOST. Every model
		 * change runs inside Blockbench's own undo system, so an agent edit
		 * undoes and redoes like a mouse edit. */

		function requireProject() {
			if (!Project) throw new Error('no project is open yet');
			return Project;
		}

		function readVector(args, key) {
			const raw = args[key];
			if (raw === undefined || raw === null) return null;
			if (!Array.isArray(raw) || raw.length !== 3
					|| !raw.every(v => typeof v === 'number' && Number.isFinite(v))) {
				throw new Error(key + ' must be three numbers [x, y, z]');
			}
			return raw.slice();
		}

		function cubeSummary(cube) {
			return {
				uuid: cube.uuid,
				name: cube.name,
				from: cube.from.slice(),
				to: cube.to.slice(),
				size: cube.size()
			};
		}

		function selectionSummary() {
			return Outliner.selected.map(el => ({
				uuid: el.uuid, name: el.name, type: el.type
			}));
		}

		function findCube(args) {
			const uuid = typeof args.uuid === 'string' ? args.uuid.trim() : '';
			const name = typeof args.name === 'string' ? args.name.trim() : '';
			if (!uuid && !name) throw new Error('remove_cube needs a name or a uuid');
			if (uuid) {
				const cube = Cube.all.find(c => c.uuid === uuid);
				if (!cube) throw new Error('no cube with uuid ' + uuid);
				return cube;
			}
			const matches = Cube.all.filter(c => c.name === name);
			if (!matches.length) throw new Error('no cube named ' + name);
			if (matches.length > 1) {
				throw new Error(matches.length + ' cubes are named ' + name
					+ ' - use a uuid: ' + matches.map(c => c.uuid).join(', '));
			}
			return matches[0];
		}

		function opStatus() {
			if (!Project) return {open: false};
			return {
				open: true,
				name: Project.name || 'untitled',
				format: Format.id,
				cubes: Cube.all.length,
				elements: Project.elements.length,
				selected: selectionSummary(),
				textures: Texture.all.map(tex => ({
					name: tex.name, width: tex.width, height: tex.height
				}))
			};
		}

		function opAddCube(args) {
			requireProject();
			const data = {};
			if (typeof args.name === 'string' && args.name.trim()) {
				data.name = args.name.trim();
			}
			const position = readVector(args, 'position');
			const size = readVector(args, 'size');
			if (position) data.from = position;
			if (size) {
				if (size.some(v => v <= 0)) throw new Error('size must be positive');
				data.size = size;
			}
			if (typeof settings !== 'undefined' && settings.autouv) {
				data.autouv = settings.autouv.value ? 1 : 0;
			}

			Undo.initEdit({outliner: true, elements: [], selection: true});
			let cube;
			try {
				cube = new Cube(data).init();
				if (!cube.box_uv) cube.mapAutoUV();
				const group = getCurrentGroup();
				if (group) cube.addTo(group);
				unselectAllElements();
				cube.select();
				Canvas.updateView({
					elements: [cube],
					element_aspects: {transform: true, geometry: true, faces: true}
				});
			} catch (err) {
				Undo.cancelEdit(true);
				throw err;
			}
			Undo.finishEdit('Add cube',
				{outliner: true, elements: [cube], selection: true});
			return cubeSummary(cube);
		}

		function opRemoveCube(args) {
			requireProject();
			const cube = findCube(args);
			const summary = cubeSummary(cube);
			Undo.initEdit({outliner: true, elements: [cube], selection: true});
			cube.remove(false);
			Undo.finishEdit('Remove cube', {outliner: true, selection: true});
			return summary;
		}

		function opSelect(args) {
			requireProject();
			const uuid = typeof args.uuid === 'string' ? args.uuid.trim() : '';
			if (!uuid) return {selected: selectionSummary()};
			const element = Outliner.elements.find(el => el.uuid === uuid)
				|| Group.all.find(g => g.uuid === uuid);
			if (!element) throw new Error('no element with uuid ' + uuid);
			element.clickSelect();
			return {selected: selectionSummary()};
		}

		function opUndo() {
			requireProject();
			if (Undo.index < 1) {
				return {index: Undo.index, total: Undo.history.length, changed: false};
			}
			Undo.undo();
			return {index: Undo.index, total: Undo.history.length, changed: true};
		}

		function opRedo() {
			requireProject();
			if (Undo.index >= Undo.history.length) {
				return {index: Undo.index, total: Undo.history.length, changed: false};
			}
			Undo.redo();
			return {index: Undo.index, total: Undo.history.length, changed: true};
		}

		/* A viewport render when a 3D preview exists, else the default
		 * texture's canvas. The result names which source it used. */
		function opExportPng() {
			requireProject();
			const preview = Preview.selected;
			if (preview) {
				return new Promise((resolve, reject) => {
					Screencam.advancedScreenshot(preview, {
						angle_preset: 'view',
						resolution: [512, 512],
						anti_aliasing: 'msaa',
						show_gizmos: false,
						shading: settings.shading.value
					}, dataUrl => {
						const text = String(dataUrl || '');
						const comma = text.indexOf(',');
						if (comma < 0) return reject(new Error('the preview returned no PNG'));
						resolve({
							source: 'preview', mime: 'image/png',
							png: text.slice(comma + 1),
							width: 512, height: 512
						});
					});
				});
			}
			const tex = Texture.getDefault() || Texture.all[0];
			if (tex && tex.canvas) {
				const dataUrl = tex.canvas.toDataURL('image/png');
				return {
					source: 'texture', mime: 'image/png',
					png: dataUrl.slice(dataUrl.indexOf(',') + 1),
					width: tex.width, height: tex.height
				};
			}
			throw new Error('nothing to export: no 3D preview and no texture');
		}

		/* Exactly the ops this plugin answers, advertised in the relay hello. */
		const OPS = {
			status: opStatus,
			add_cube: opAddCube,
			remove_cube: opRemoveCube,
			select: opSelect,
			undo: opUndo,
			redo: opRedo,
			export_png: opExportPng
		};

		async function executeOp(op, args) {
			if (!Object.hasOwn(OPS, op)) return {ok: false, error: 'unknown op: ' + op};
			const handler = OPS[op];
			try {
				const result = await handler(args || {});
				return {ok: true, result: result === undefined ? null : result};
			} catch (err) {
				return {ok: false, error: String((err && err.message) || err)};
			}
		}

		function openAsset() {
			const h = host();
			if (!h) return quick('Open this editor from GAM');
			h.loadDocument().then(doc => {
				if (!doc) return;
				const parsed = JSON.parse(doc.text);
				const format = (parsed.meta || {}).model_format;
				setupProject(Formats[format] || Formats.free);
				Codecs.project.parse(parsed, doc.filename || 'gam.bbmodel');
				quick('GAM: loaded ' + (doc.name || 'the asset'));
			}).catch(fail);
		}

		function saveDocument() {
			const h = host();
			if (!h) return quick('Open this editor from GAM');
			if (!Project) return quick('Nothing open');
			const model = Codecs.project.compile({raw: true});
			h.saveDocument(JSON.stringify(model),
				(Project.name || 'model') + '.bbmodel')
				.then(row => quick('GAM: document saved'
					+ (row && row.version ? ' (' + row.version + ')' : '')))
				.catch(fail);
		}

		function publishPreview() {
			const h = host();
			if (!h) return quick('Open this editor from GAM');
			if (!Preview.selected) return quick('Nothing to render');
			Screencam.advancedScreenshot(Preview.selected, {
				angle_preset: 'view',
				resolution: [512, 512],
				anti_aliasing: 'msaa',
				show_gizmos: false,
				shading: settings.shading.value
			}, data_url => {
				const model = Codecs.project.compile({raw: true});
				h.publishFinal(data_url, JSON.stringify(model),
					(Project.name || 'model') + '.bbmodel')
					.then(() => quick('GAM: game art saved'))
					.catch(fail);
			});
		}

		const actions = [
			new Action('gam_open', {
				name: 'GAM: Open asset',
				description: 'Load the asset this editor was opened for',
				icon: 'fa-download',
				category: 'file',
				click: openAsset
			}),
			new Action('gam_save_document', {
				name: 'GAM: Save document',
				description: 'Save the .bbmodel as the asset document',
				icon: 'fa-upload',
				category: 'file',
				click: saveDocument
			}),
			new Action('gam_publish_preview', {
				name: 'GAM: Publish preview as game art',
				description: 'Render the preview and upload it as game art',
				icon: 'fa-camera',
				category: 'file',
				click: publishPreview
			})
		];
		actions.forEach(action => MenuBar.addAction(action, 'file'));

		// the wrapper may set GAM_HOST after the editor boots: wait for it,
		// then publish the op dispatcher and open the asset once
		let tries = 0;
		const timer = setInterval(() => {
			const h = host();
			if (h) {
				clearInterval(timer);
				h.ops = Object.keys(OPS);
				h.executeOp = executeOp;
				openAsset();
			} else if (++tries > 200) {
				clearInterval(timer);
			}
		}, 150);
	}
});
