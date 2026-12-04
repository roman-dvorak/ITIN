(function () {
  const mountNode = document.getElementById("asset-overview-root");
  if (!mountNode) {
    return;
  }

  const config = JSON.parse(mountNode.dataset.config || "{}");
  const csrfToken = mountNode.dataset.csrf || "";
  const element = React.createElement;

  // Lucide icon shapes (lucide.dev, ISC license), inlined so React owns the SVG markup:
  // lucide.createIcons() would replace DOM nodes that React manages.
  const ICONS = {
    wifi: [["path",{"d":"M12 20h.01"}],["path",{"d":"M2 8.82a15 15 0 0 1 20 0"}],["path",{"d":"M5 12.859a10 10 0 0 1 14 0"}],["path",{"d":"M8.5 16.429a5 5 0 0 1 7 0"}]],
    ethernet: [["path",{"d":"M10 8v1"}],["path",{"d":"M14 8v1"}],["path",{"d":"M18 8v1"}],["path",{"d":"M19 17a2 2 0 0 0-1.765 1.059l-.47.882A2 2 0 0 1 15 20H9a2 2 0 0 1-1.765-1.059l-.47-.882A2 2 0 0 0 5 17H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2z"}],["path",{"d":"M6 8v1"}]],
    virtual: [["path",{"d":"M12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83z"}],["path",{"d":"M2 12a1 1 0 0 0 .58.91l8.6 3.91a2 2 0 0 0 1.65 0l8.58-3.9A1 1 0 0 0 22 12"}],["path",{"d":"M2 17a1 1 0 0 0 .58.91l8.6 3.91a2 2 0 0 0 1.65 0l8.58-3.9A1 1 0 0 0 22 17"}]],
    network: [["rect",{"x":"16","y":"16","width":"6","height":"6","rx":"1"}],["rect",{"x":"2","y":"16","width":"6","height":"6","rx":"1"}],["rect",{"x":"9","y":"2","width":"6","height":"6","rx":"1"}],["path",{"d":"M5 16v-3a1 1 0 0 1 1-1h12a1 1 0 0 1 1 1v3"}],["path",{"d":"M12 12V8"}]],
    chevronRight: [["path",{"d":"m9 18 6-6-6-6"}]],
    chevronDown: [["path",{"d":"m6 9 6 6 6-6"}]],
    save: [["path",{"d":"M15.2 3a2 2 0 0 1 1.4.6l3.8 3.8a2 2 0 0 1 .6 1.4V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z"}],["path",{"d":"M17 21v-7a1 1 0 0 0-1-1H8a1 1 0 0 0-1 1v7"}],["path",{"d":"M7 3v4a1 1 0 0 0 1 1h7"}]],
    loader: [["path",{"d":"M21 12a9 9 0 1 1-6.219-8.56"}]],
    refresh: [["path",{"d":"M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"}],["path",{"d":"M21 3v5h-5"}],["path",{"d":"M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"}],["path",{"d":"M8 16H3v5"}]],
    monitor: [["rect",{"width":"20","height":"14","x":"2","y":"3","rx":"2"}],["line",{"x1":"8","x2":"16","y1":"21","y2":"21"}],["line",{"x1":"12","x2":"12","y1":"17","y2":"21"}]],
    triangleAlert: [["path",{"d":"m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"}],["path",{"d":"M12 9v4"}],["path",{"d":"M12 17h.01"}]],
    circleAlert: [["circle",{"cx":"12","cy":"12","r":"10"}],["line",{"x1":"12","x2":"12","y1":"8","y2":"12"}],["line",{"x1":"12","x2":"12.01","y1":"16","y2":"16"}]],
    circleCheck: [["circle",{"cx":"12","cy":"12","r":"10"}],["path",{"d":"m16 9-5.5 5.5L8 12"}]],
    circleOff: [["path",{"d":"m2 2 20 20"}],["path",{"d":"M8.35 2.69A10 10 0 0 1 21.3 15.65"}],["path",{"d":"M19.08 19.08A10 10 0 1 1 4.92 4.92"}]],
    clipboardPaste: [["path",{"d":"M12 14h8"}],["path",{"d":"M16 4h2a2 2 0 0 1 2 2v2.37"}],["path",{"d":"m17 17 3-3-3-3"}],["path",{"d":"M8 4H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-.37"}],["rect",{"x":"8","y":"2","width":"8","height":"4","rx":"1"}]],
    history: [["path",{"d":"M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"}],["path",{"d":"M3 3v5h5"}],["path",{"d":"M12 7v5l4 2"}]],
    globe: [["circle",{"cx":"12","cy":"12","r":"10"}],["path",{"d":"M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20"}],["path",{"d":"M2 12h20"}]],
  };

  function icon(name, options) {
    const opts = options || {};
    const size = opts.size || 14;
    const nodes = ICONS[name] || [];
    return element(
      "svg",
      {
        key: opts.key,
        xmlns: "http://www.w3.org/2000/svg",
        width: size,
        height: size,
        viewBox: "0 0 24 24",
        fill: "none",
        stroke: "currentColor",
        strokeWidth: 2,
        strokeLinecap: "round",
        strokeLinejoin: "round",
        className: "inline-block shrink-0 " + (opts.className || ""),
        "aria-hidden": opts.title ? undefined : "true",
        role: opts.title ? "img" : undefined,
      },
      opts.title ? element("title", null, opts.title) : null,
      nodes.map(function (node, index) {
        return element(node[0], Object.assign({ key: index }, node[1]));
      })
    );
  }

  // Interface kinds as returned by the API (NetworkInterface.kind).
  const INTERFACE_KINDS = {
    wifi: { icon: "wifi", label: "WiFi", className: "text-sky-600" },
    ethernet: { icon: "ethernet", label: "Ethernet", className: "text-slate-700" },
    virtual: { icon: "virtual", label: "Virtual", className: "text-violet-500" },
    other: { icon: "network", label: "Other", className: "text-slate-400" },
  };
  const PORT_KIND_TO_INTERFACE_KIND = { WIFI: "wifi", RJ45: "ethernet", SFP: "ethernet", VIRTUAL: "virtual" };

  function interfaceKindIcon(kind, size) {
    const spec = INTERFACE_KINDS[kind] || INTERFACE_KINDS.other;
    return icon(spec.icon, { size: size || 14, className: spec.className, title: spec.label });
  }

  function portKindIcon(portKind, size) {
    return interfaceKindIcon(PORT_KIND_TO_INTERFACE_KIND[portKind] || "other", size);
  }

  function iconLabel(iconNode, label) {
    return element("span", { className: "inline-flex items-center gap-1.5" }, iconNode, label);
  }

  function normalizeAssetRow(item) {
    return {
      id: item.id,
      name: item.name,
      ownerId: item.owner ? String(item.owner.id) : "",
      status: item.status || "ACTIVE",
      groupIds: item.groups ? item.groups.map(function (group) { return String(group.id); }) : [],
      osFamilyId: item.os_family ? String(item.os_family.id) : "",
      osVersion: item.os_version ? String(item.os_version.version || "") : "",
      ports: item.ports || [],
      unassignedInterfaces: item.unassigned_interfaces || [],
      lifecycle: item.lifecycle || null,
      osSupport: item.os_family ? item.os_family.support_status : null,
    };
  }

  function normalizeInterfaceRow(item) {
    const activeIp = item.active_ip || null;
    return {
      id: item.id,
      assetId: item.asset_id,
      assetName: item.asset_name,
      portId: item.port ? String(item.port) : "",
      identifier: item.identifier || "",
      macAddress: item.mac_address || "",
      kind: item.kind || "other",
      notes: item.notes || "",
      active: !!item.active,
      networkId: activeIp && activeIp.network ? String(activeIp.network.id) : "",
      ipAddress: activeIp ? activeIp.address || "" : "",
      ipStatus: activeIp ? activeIp.status || "STATIC" : "STATIC",
      hostname: activeIp ? activeIp.hostname || "" : "",
      hadActiveIp: !!activeIp,
      ipHistory: item.ip_history || [],
    };
  }

  function cloneAssetRowsById(rows) {
    return rows.reduce(function (acc, row) {
      acc[row.id] = Object.assign({}, row, { groupIds: row.groupIds.slice() });
      return acc;
    }, {});
  }

  function cloneInterfaceRowsById(rows) {
    return rows.reduce(function (acc, row) {
      acc[row.id] = Object.assign({}, row, {
        ipHistory: row.ipHistory.slice(),
      });
      return acc;
    }, {});
  }

  function flattenErrors(input, prefix, result) {
    if (result === undefined) {
      result = [];
    }
    if (prefix === undefined) {
      prefix = "";
    }
    if (input === null || input === undefined) {
      return result;
    }
    if (Array.isArray(input)) {
      input.forEach(function (item) {
        flattenErrors(item, prefix, result);
      });
      return result;
    }
    if (typeof input === "object") {
      Object.keys(input).forEach(function (key) {
        const nextPrefix = prefix ? prefix + "." + key : key;
        flattenErrors(input[key], nextPrefix, result);
      });
      return result;
    }
    result.push(prefix ? prefix + ": " + String(input) : String(input));
    return result;
  }

  function OverviewApp() {
    const [activeView, setActiveView] = React.useState("asset");

    const [assetRows, setAssetRows] = React.useState([]);
    const [savedAssetRows, setSavedAssetRows] = React.useState({});
    const [assetErrors, setAssetErrors] = React.useState({});
    const [savingAssetIds, setSavingAssetIds] = React.useState([]);
    const [expandedAssets, setExpandedAssets] = React.useState({});

    const [interfaceRows, setInterfaceRows] = React.useState([]);
    const [savedInterfaceRows, setSavedInterfaceRows] = React.useState({});
    const [interfaceErrors, setInterfaceErrors] = React.useState({});
    const [savingInterfaceIds, setSavingInterfaceIds] = React.useState([]);

    const [lookups, setLookups] = React.useState({
      users: [],
      groups: [],
      osFamilies: [],
      networks: [],
      ports: [],
    });

    const [bulkTextAsset, setBulkTextAsset] = React.useState("");
    const [bulkInfoAsset, setBulkInfoAsset] = React.useState("");
    const [bulkTextInterface, setBulkTextInterface] = React.useState("");
    const [bulkInfoInterface, setBulkInfoInterface] = React.useState("");
    const [globalError, setGlobalError] = React.useState("");

    const portsByAsset = React.useMemo(function () {
      return lookups.ports.reduce(function (acc, port) {
        const key = String(port.asset_id);
        if (!acc[key]) {
          acc[key] = [];
        }
        acc[key].push(port);
        return acc;
      }, {});
    }, [lookups.ports]);

    const loadAssets = React.useCallback(function () {
      return fetch(config.apiBaseUrl + "/assets/?type=COMPUTER", {
        credentials: "same-origin",
      })
        .then(function (response) {
          if (!response.ok) {
            throw new Error("load assets failed");
          }
          return response.json();
        })
        .then(function (data) {
          const normalized = data.map(normalizeAssetRow);
          setAssetRows(normalized);
          setSavedAssetRows(cloneAssetRowsById(normalized));
        });
    }, []);

    const loadInterfaces = React.useCallback(function () {
      return fetch(config.apiBaseUrl + "/interfaces/?q=", {
        credentials: "same-origin",
      })
        .then(function (response) {
          if (!response.ok) {
            throw new Error("load interfaces failed");
          }
          return response.json();
        })
        .then(function (data) {
          const normalized = data.map(normalizeInterfaceRow);
          setInterfaceRows(normalized);
          setSavedInterfaceRows(cloneInterfaceRowsById(normalized));
        });
    }, []);

    const loadLookups = React.useCallback(function () {
      // A failing lookup leaves its list empty instead of breaking the whole overview.
      function fetchList(path) {
        return fetch(config.apiBaseUrl + path, { credentials: "same-origin" })
          .then(function (response) {
            return response.ok ? response.json() : [];
          })
          .then(function (data) {
            return Array.isArray(data) ? data : [];
          })
          .catch(function () {
            return [];
          });
      }
      return Promise.all([
        fetchList("/users-lookup/?q="),
        fetchList("/groups/?q="),
        fetchList("/os-families/?q="),
        fetchList("/networks/?q="),
        fetchList("/ports/?q="),
      ]).then(function (results) {
        setLookups({
          users: results[0],
          groups: results[1],
          osFamilies: results[2],
          networks: results[3],
          ports: results[4],
        });
      });
    }, []);

    const reloadAll = React.useCallback(function () {
      return Promise.all([loadAssets(), loadInterfaces(), loadLookups()]);
    }, [loadAssets, loadInterfaces, loadLookups]);

    React.useEffect(function () {
      reloadAll().catch(function () {
        setGlobalError("Failed to load overview data.");
      });
    }, [reloadAll]);

    function setAssetValue(rowId, key, value) {
      setAssetRows(function (currentRows) {
        return currentRows.map(function (row) {
          if (row.id !== rowId) {
            return row;
          }
          return Object.assign({}, row, { [key]: value });
        });
      });
      setAssetErrors(function (current) {
        const next = Object.assign({}, current);
        delete next[rowId];
        return next;
      });
    }

    function setAssetGroupValues(rowId, selectedValues) {
      setAssetRows(function (currentRows) {
        return currentRows.map(function (row) {
          if (row.id !== rowId) {
            return row;
          }
          return Object.assign({}, row, { groupIds: selectedValues });
        });
      });
      setAssetErrors(function (current) {
        const next = Object.assign({}, current);
        delete next[rowId];
        return next;
      });
    }

    function setInterfaceValue(rowId, key, value) {
      setInterfaceRows(function (currentRows) {
        return currentRows.map(function (row) {
          if (row.id !== rowId) {
            return row;
          }
          return Object.assign({}, row, { [key]: value });
        });
      });
      setInterfaceErrors(function (current) {
        const next = Object.assign({}, current);
        delete next[rowId];
        return next;
      });
    }

    function revertAssetRow(rowId) {
      const saved = savedAssetRows[rowId];
      if (!saved) {
        return;
      }
      setAssetRows(function (currentRows) {
        return currentRows.map(function (row) {
          if (row.id !== rowId) {
            return row;
          }
          return Object.assign({}, saved, { groupIds: saved.groupIds.slice() });
        });
      });
      setAssetErrors(function (current) {
        const next = Object.assign({}, current);
        delete next[rowId];
        return next;
      });
    }

    function revertInterfaceRow(rowId) {
      const saved = savedInterfaceRows[rowId];
      if (!saved) {
        return;
      }
      setInterfaceRows(function (currentRows) {
        return currentRows.map(function (row) {
          if (row.id !== rowId) {
            return row;
          }
          return Object.assign({}, saved, { ipHistory: saved.ipHistory.slice() });
        });
      });
      setInterfaceErrors(function (current) {
        const next = Object.assign({}, current);
        delete next[rowId];
        return next;
      });
    }

    function handleAssetCellKeyDown(event, rowId) {
      if (event.key === "Enter") {
        event.preventDefault();
        saveAssetRow(rowId);
      } else if (event.key === "Escape") {
        event.preventDefault();
        revertAssetRow(rowId);
      }
    }

    function handleInterfaceCellKeyDown(event, rowId) {
      if (event.key === "Enter") {
        event.preventDefault();
        saveInterfaceRow(rowId);
      } else if (event.key === "Escape") {
        event.preventDefault();
        revertInterfaceRow(rowId);
      }
    }

    function saveAssetRow(rowId) {
      if (!config.canEdit) {
        return;
      }

      const row = assetRows.find(function (item) {
        return item.id === rowId;
      });
      if (!row) {
        return;
      }

      setSavingAssetIds(function (current) {
        return current.concat(rowId);
      });

      const payload = {
        owner: row.ownerId ? Number(row.ownerId) : null,
        status: row.status,
        groups: row.groupIds.map(function (id) {
          return Number(id);
        }),
        os_family: row.osFamilyId ? Number(row.osFamilyId) : null,
        os_version: row.osVersion || "",
      };

      fetch(config.apiBaseUrl + "/assets/" + rowId + "/", {
        method: "PATCH",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrfToken,
        },
        body: JSON.stringify(payload),
      })
        .then(function (response) {
          if (!response.ok) {
            return response.json().then(function (errorData) {
              throw errorData;
            });
          }
          return response.json();
        })
        .then(function () {
          return Promise.all([loadAssets(), loadLookups()]).then(function () {
            setAssetErrors(function (current) {
              const next = Object.assign({}, current);
              delete next[rowId];
              return next;
            });
          });
        })
        .catch(function (errorData) {
          const lines = flattenErrors(errorData);
          setAssetErrors(function (current) {
            return Object.assign({}, current, {
              [rowId]: lines.join(" | ") || "Save failed.",
            });
          });
        })
        .finally(function () {
          setSavingAssetIds(function (current) {
            return current.filter(function (id) {
              return id !== rowId;
            });
          });
        });
    }

    function saveInterfaceRow(rowId) {
      if (!config.canEdit) {
        return;
      }

      const row = interfaceRows.find(function (item) {
        return item.id === rowId;
      });
      if (!row) {
        return;
      }

      if (row.ipAddress && !row.networkId) {
        setInterfaceErrors(function (current) {
          return Object.assign({}, current, {
            [rowId]: "network: Select network when IP is set.",
          });
        });
        return;
      }

      setSavingInterfaceIds(function (current) {
        return current.concat(rowId);
      });

      const payload = {
        identifier: row.identifier,
        mac_address: row.macAddress || null,
        notes: row.notes || "",
        active: row.active,
        port: row.portId ? Number(row.portId) : null,
      };

      if (row.networkId && row.ipAddress) {
        payload.network = Number(row.networkId);
        payload.address = row.ipAddress;
        payload.ip_status = row.ipStatus || "STATIC";
        payload.hostname = row.hostname || "";
      } else if (row.networkId && !row.ipAddress) {
        payload.network = Number(row.networkId);
        payload.clear_ip = true;
      } else if (!row.networkId && !row.ipAddress && row.hadActiveIp) {
        payload.clear_ip = true;
      }

      fetch(config.apiBaseUrl + "/interfaces/" + rowId + "/", {
        method: "PATCH",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrfToken,
        },
        body: JSON.stringify(payload),
      })
        .then(function (response) {
          if (!response.ok) {
            return response.json().then(function (errorData) {
              throw errorData;
            });
          }
          return response.json();
        })
        .then(function () {
          return Promise.all([loadInterfaces(), loadAssets(), loadLookups()]).then(function () {
            setInterfaceErrors(function (current) {
              const next = Object.assign({}, current);
              delete next[rowId];
              return next;
            });
          });
        })
        .catch(function (errorData) {
          const lines = flattenErrors(errorData);
          setInterfaceErrors(function (current) {
            return Object.assign({}, current, {
              [rowId]: lines.join(" | ") || "Save failed.",
            });
          });
        })
        .finally(function () {
          setSavingInterfaceIds(function (current) {
            return current.filter(function (id) {
              return id !== rowId;
            });
          });
        });
    }

    function parseAssetBulkRows(text) {
      return text
        .split("\n")
        .map(function (line) {
          return line.trim();
        })
        .filter(Boolean)
        .map(function (line) {
          const values = line.split("\t");
          const row = { id: Number(values[0]) };

          if (values[1]) {
            row.owner = Number(values[1]);
          }
          if (values[2]) {
            row.status = values[2];
          }
          if (values[3]) {
            row.os_family = Number(values[3]);
          }
          if (values[4]) {
            row.os_version = values[4];
          }
          if (values[5]) {
            row.groups = values[5]
              .split(",")
              .map(function (part) { return part.trim(); })
              .filter(Boolean)
              .map(function (part) { return Number(part); });
          }

          return row;
        });
    }

    function parseInterfaceBulkRows(text) {
      return text
        .split("\n")
        .map(function (line) {
          return line.trim();
        })
        .filter(Boolean)
        .map(function (line) {
          const values = line.split("\t");
          const row = { id: Number(values[0]) };

          if (values[1]) {
            row.port = Number(values[1]);
          }
          if (values[2]) {
            row.mac_address = values[2];
          }
          if (values[3]) {
            row.network = Number(values[3]);
          }
          if (values[4]) {
            row.address = values[4];
          }
          if (values[5]) {
            row.ip_status = values[5];
          }
          if (values[6]) {
            row.hostname = values[6];
          }
          return row;
        });
    }

    function submitAssetBulkPaste() {
      if (!config.canEdit) {
        return;
      }
      setBulkInfoAsset("");
      setGlobalError("");
      let rowsPayload = [];
      try {
        rowsPayload = parseAssetBulkRows(bulkTextAsset);
      } catch (_error) {
        setBulkInfoAsset("Bulk parse error.");
        return;
      }

      if (rowsPayload.length === 0) {
        setBulkInfoAsset("No rows to import.");
        return;
      }

      fetch(config.apiBaseUrl + "/assets/bulk_update/", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrfToken,
        },
        body: JSON.stringify({ rows: rowsPayload }),
      })
        .then(function (response) {
          return response.json().then(function (data) {
            return { status: response.status, data: data };
          });
        })
        .then(function (result) {
          const failed = (result.data.results || []).filter(function (item) {
            return !item.success;
          });
          if (failed.length > 0) {
            setBulkInfoAsset("Bulk finished with " + failed.length + " row errors.");
          } else {
            setBulkInfoAsset("Bulk update successful.");
          }
          return Promise.all([loadAssets(), loadLookups()]);
        })
        .catch(function () {
          setBulkInfoAsset("Bulk update failed.");
        });
    }

    function submitInterfaceBulkPaste() {
      if (!config.canEdit) {
        return;
      }
      setBulkInfoInterface("");
      setGlobalError("");
      let rowsPayload = [];
      try {
        rowsPayload = parseInterfaceBulkRows(bulkTextInterface);
      } catch (_error) {
        setBulkInfoInterface("Bulk parse error.");
        return;
      }

      if (rowsPayload.length === 0) {
        setBulkInfoInterface("No rows to import.");
        return;
      }

      fetch(config.apiBaseUrl + "/interfaces/bulk_update/", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrfToken,
        },
        body: JSON.stringify({ rows: rowsPayload }),
      })
        .then(function (response) {
          return response.json().then(function (data) {
            return { status: response.status, data: data };
          });
        })
        .then(function (result) {
          const failed = (result.data.results || []).filter(function (item) {
            return !item.success;
          });
          if (failed.length > 0) {
            setBulkInfoInterface("Bulk finished with " + failed.length + " row errors.");
          } else {
            setBulkInfoInterface("Bulk update successful.");
          }
          return Promise.all([loadInterfaces(), loadAssets(), loadLookups()]);
        })
        .catch(function () {
          setBulkInfoInterface("Bulk update failed.");
        });
    }

    function renderSelectOptions(items, valueKey, labelFn) {
      return items.map(function (item) {
        return element(
          "option",
          {
            key: String(item[valueKey]),
            value: String(item[valueKey]),
          },
          labelFn(item)
        );
      });
    }

    function cellClass(hasError) {
      return "rounded border px-2 py-1 " + (hasError ? "border-red-400 bg-red-50" : "border-slate-300");
    }

    function renderLifecycleIcon(percentage) {
      if (percentage === null || percentage === undefined) {
        return null;
      }
      
      const radius = 8;
      const circumference = 2 * Math.PI * radius;
      const progress = (percentage / 100) * circumference;
      
      let color = "#10b981"; // green
      if (percentage > 80) {
        color = "#ef4444"; // red
      } else if (percentage > 60) {
        color = "#f59e0b"; // orange
      }
      
      return element(
        "svg",
        { width: "20", height: "20", viewBox: "0 0 20 20", className: "inline-block" },
        element("circle", {
          cx: "10",
          cy: "10",
          r: String(radius),
          fill: "none",
          stroke: "#e5e7eb",
          strokeWidth: "2",
        }),
        element("circle", {
          cx: "10",
          cy: "10",
          r: String(radius),
          fill: "none",
          stroke: color,
          strokeWidth: "2",
          strokeDasharray: String(circumference),
          strokeDashoffset: String(circumference - progress),
          transform: "rotate(-90 10 10)",
          style: { transition: "stroke-dashoffset 0.3s" },
        })
      );
    }

    function renderOSWarningIcon() {
      return element(
        "span",
        { className: "ml-1 inline-flex", title: "Unsupported OS" },
        icon("triangleAlert", { size: 16, className: "text-red-500", title: "Unsupported OS" })
      );
    }

    function renderSaveButton(saving, onClick) {
      return element(
        "button",
        {
          type: "button",
          className:
            "inline-flex items-center gap-1.5 rounded bg-slate-900 px-3 py-1 text-xs font-medium text-white disabled:cursor-not-allowed disabled:bg-slate-300",
          disabled: !config.canEdit || saving,
          onClick: onClick,
        },
        icon(saving ? "loader" : "save", { size: 13, className: saving ? "animate-spin" : "" }),
        saving ? "Saving..." : "Save"
      );
    }

    function renderRowError(key, colSpan, message) {
      return element(
        "tr",
        { key: key },
        element(
          "td",
          { colSpan: colSpan, className: "px-3 py-2 text-xs text-red-700" },
          iconLabel(icon("circleAlert", { size: 14, className: "text-red-600" }), message)
        )
      );
    }

    function renderActiveState(active) {
      return active
        ? iconLabel(icon("circleCheck", { size: 13, className: "text-emerald-600" }), "active")
        : iconLabel(icon("circleOff", { size: 13, className: "text-slate-400" }), element("span", { className: "text-slate-500" }, "inactive"));
    }

    // Small Ethernet / WiFi badges next to an asset name: one icon per kind with a MAC count.
    function renderAssetInterfaceKinds(assetRow) {
      const byKind = {};
      const allInterfaces = [];
      (assetRow.ports || []).forEach(function (port) {
        (port.interfaces || []).forEach(function (iface) {
          allInterfaces.push(iface);
        });
      });
      (assetRow.unassignedInterfaces || []).forEach(function (iface) {
        allInterfaces.push(iface);
      });
      allInterfaces.forEach(function (iface) {
        if (!iface.active || !iface.mac_address) {
          return;
        }
        const kind = iface.kind || "other";
        byKind[kind] = byKind[kind] || [];
        byKind[kind].push(iface.identifier + " " + iface.mac_address);
      });
      const kinds = ["ethernet", "wifi", "virtual", "other"].filter(function (kind) {
        return byKind[kind];
      });
      if (kinds.length === 0) {
        return null;
      }
      return element(
        "span",
        { className: "ml-2 inline-flex items-center gap-1.5 align-middle" },
        kinds.map(function (kind) {
          const spec = INTERFACE_KINDS[kind];
          return element(
            "span",
            {
              key: kind,
              className: "inline-flex items-center gap-0.5 rounded bg-slate-100 px-1 py-0.5 text-[11px] font-normal text-slate-600",
              title: spec.label + ":\n" + byKind[kind].join("\n"),
            },
            interfaceKindIcon(kind, 12),
            byKind[kind].length > 1 ? String(byKind[kind].length) : null
          );
        })
      );
    }

    function toggleExpandedAsset(assetId) {
      setExpandedAssets(function (current) {
        const next = Object.assign({}, current);
        next[assetId] = !current[assetId];
        return next;
      });
    }

    function renderNetworkHierarchy(assetRow) {
      const rows = [];

      assetRow.ports.forEach(function (port) {
        rows.push(
          element(
            "tr",
            { key: "port-" + port.id },
            element("td", { className: "px-2 py-1 font-semibold text-slate-800" }, "Port"),
            element("td", { className: "px-2 py-1 font-semibold" }, iconLabel(portKindIcon(port.port_kind, 14), port.name)),
            element("td", { className: "px-2 py-1" }, port.port_kind),
            element("td", { className: "px-2 py-1" }, renderActiveState(port.active)),
            element("td", { className: "px-2 py-1 text-xs text-slate-600" }, port.notes || "-")
          )
        );

        if (!port.interfaces || port.interfaces.length === 0) {
          rows.push(
            element(
              "tr",
              { key: "port-empty-" + port.id, className: "bg-slate-50" },
              element("td", { className: "px-2 py-1" }, "Interface"),
              element("td", { className: "px-2 py-1", colSpan: 4 }, "No interfaces")
            )
          );
          return;
        }

        port.interfaces.forEach(function (iface) {
          const ipText = (iface.ips || []).map(function (ipItem) {
            const status = ipItem.active ? "active" : "inactive";
            return ipItem.address + " (" + ipItem.network.name + ", " + status + ")";
          });
          rows.push(
            element(
              "tr",
              { key: "iface-" + iface.id, className: "bg-slate-50" },
              element("td", { className: "px-2 py-1 text-slate-700" }, "Interface"),
              element("td", { className: "px-2 py-1 pl-6" }, iconLabel(interfaceKindIcon(iface.kind, 13), iface.identifier)),
              element("td", { className: "px-2 py-1 font-mono" }, iface.mac_address || "-"),
              element("td", { className: "px-2 py-1" }, renderActiveState(iface.active)),
              element("td", { className: "px-2 py-1 text-xs" }, ipText.length ? ipText.join("; ") : "-")
            )
          );
        });
      });

      (assetRow.unassignedInterfaces || []).forEach(function (iface) {
        const ipText = (iface.ips || []).map(function (ipItem) {
          const status = ipItem.active ? "active" : "inactive";
          return ipItem.address + " (" + ipItem.network.name + ", " + status + ")";
        });
        rows.push(
          element(
            "tr",
            { key: "unassigned-" + iface.id, className: "bg-amber-50" },
            element("td", { className: "px-2 py-1 text-amber-800" }, "Interface"),
            element("td", { className: "px-2 py-1" }, iconLabel(interfaceKindIcon(iface.kind, 13), "Unassigned / " + iface.identifier)),
            element("td", { className: "px-2 py-1 font-mono" }, iface.mac_address || "-"),
            element("td", { className: "px-2 py-1" }, renderActiveState(iface.active)),
            element("td", { className: "px-2 py-1 text-xs" }, ipText.length ? ipText.join("; ") : "-")
          )
        );
      });

      if (rows.length === 0) {
        rows.push(
          element(
            "tr",
            { key: "empty-all" },
            element("td", { className: "px-2 py-1 text-slate-500", colSpan: 5 }, "No network data")
          )
        );
      }

      return element(
        "table",
        { className: "min-w-full divide-y divide-slate-200 text-xs" },
        element(
          "thead",
          { className: "bg-slate-100" },
          element(
            "tr",
            null,
            ["Type", "Name / Identifier", "MAC / Port kind", "State", "IPs"].map(function (label) {
              return element(
                "th",
                { key: label, className: "px-2 py-1 text-left font-medium text-slate-600" },
                label
              );
            })
          )
        ),
        element("tbody", { className: "divide-y divide-slate-200" }, rows)
      );
    }

    function renderAssetView() {
      return element(
        "div",
        null,
        config.canEdit
          ? element(
              "div",
              { className: "mb-4 rounded border border-slate-200 bg-slate-50 p-3" },
              element("p", { className: "mb-2 text-xs font-semibold uppercase tracking-wide text-slate-600" }, iconLabel(icon("clipboardPaste", { size: 14 }), "Asset Bulk Paste")),
              element(
                "p",
                { className: "mb-2 text-xs text-slate-500" },
                "Format: id, owner_id, status, os_family_id, os_version_text, group_ids(comma) (TAB-separated)."
              ),
              element("textarea", {
                className: "mb-2 h-24 w-full rounded border border-slate-300 p-2 text-xs",
                value: bulkTextAsset,
                onChange: function (event) {
                  setBulkTextAsset(event.target.value);
                },
                placeholder: "1\t3\tACTIVE\t1\t23H2\t1,2",
              }),
              element(
                "div",
                { className: "flex items-center gap-2" },
                element(
                  "button",
                  {
                    type: "button",
                    className: "rounded bg-slate-900 px-3 py-1 text-xs font-medium text-white",
                    onClick: submitAssetBulkPaste,
                  },
                  "Apply Bulk"
                ),
                bulkInfoAsset ? element("span", { className: "text-xs text-slate-600" }, bulkInfoAsset) : null
              )
            )
          : null,
        element(
          "div",
          { className: "overflow-x-auto" },
          element(
            "table",
            { className: "min-w-full divide-y divide-slate-200 text-sm" },
            element(
              "thead",
              { className: "bg-slate-50" },
              element(
                "tr",
                null,
                ["", "Name", "Owner", "Status", "Groups", "OS Family", "OS Version", ""].map(function (label, index) {
                  // Index keys: two headers are blank, duplicate keys left a stale <th> after switching views.
                  return element(
                    "th",
                    { key: "asset-th-" + index, className: "px-3 py-2 text-left font-medium text-slate-600" },
                    label
                  );
                })
              )
            ),
            element(
              "tbody",
              { className: "divide-y divide-slate-200" },
              assetRows.map(function (row) {
                const rowError = assetErrors[row.id];
                const hasError = !!rowError;
                const saving = savingAssetIds.indexOf(row.id) !== -1;
                const isExpanded = !!expandedAssets[row.id];

                return element(
                  React.Fragment,
                  { key: row.id },
                  element(
                    "tr",
                    null,
                    element(
                      "td",
                      { className: "px-3 py-2" },
                      element(
                        "button",
                        {
                          type: "button",
                          className: "inline-flex h-6 w-6 items-center justify-center rounded border border-slate-300 text-slate-600 hover:bg-slate-100",
                          "aria-expanded": isExpanded ? "true" : "false",
                          title: isExpanded ? "Hide network details" : "Show network details",
                          onClick: function () {
                            toggleExpandedAsset(row.id);
                          },
                        },
                        icon(isExpanded ? "chevronDown" : "chevronRight", { size: 14 })
                      )
                    ),
                    element("td", { className: "whitespace-nowrap px-3 py-2 font-medium text-slate-900" }, row.name, renderAssetInterfaceKinds(row)),
                    element(
                      "td",
                      { className: "px-3 py-2" },
                      element(
                        "select",
                        {
                          className: cellClass(hasError),
                          value: row.ownerId,
                          disabled: !config.canEdit,
                          onKeyDown: function (event) {
                            handleAssetCellKeyDown(event, row.id);
                          },
                          onChange: function (event) {
                            setAssetValue(row.id, "ownerId", event.target.value);
                          },
                        },
                        [element("option", { key: "blank", value: "" }, "Select owner")].concat(
                          renderSelectOptions(lookups.users, "id", function (item) {
                            // The lookup API returns email + names (no username).
                            const name = [item.first_name, item.last_name].filter(Boolean).join(" ");
                            return name ? name + " (" + item.email + ")" : item.email;
                          })
                        )
                      )
                    ),
                    element(
                      "td",
                      { className: "px-3 py-2" },
                      element(
                        "div",
                        { className: "flex items-center gap-2" },
                        element(
                          "select",
                          {
                            className: cellClass(hasError),
                            value: row.status,
                            disabled: !config.canEdit,
                            onKeyDown: function (event) {
                              handleAssetCellKeyDown(event, row.id);
                            },
                            onChange: function (event) {
                              setAssetValue(row.id, "status", event.target.value);
                            },
                          },
                          ["ACTIVE", "STORED", "RETIRED", "LOST"].map(function (status) {
                            return element("option", { key: status, value: status }, status);
                          })
                        ),
                        row.lifecycle ? renderLifecycleIcon(row.lifecycle.percentage_elapsed) : null,
                        row.osSupport === "UNSUPPORTED" ? renderOSWarningIcon() : null
                      )
                    ),
                    element(
                      "td",
                      { className: "px-3 py-2" },
                      element(
                        "select",
                        {
                          className: cellClass(hasError) + " h-20 min-w-36",
                          multiple: true,
                          value: row.groupIds,
                          disabled: !config.canEdit,
                          onKeyDown: function (event) {
                            handleAssetCellKeyDown(event, row.id);
                          },
                          onChange: function (event) {
                            const selected = Array.from(event.target.selectedOptions).map(function (option) {
                              return option.value;
                            });
                            setAssetGroupValues(row.id, selected);
                          },
                        },
                        renderSelectOptions(lookups.groups, "id", function (item) {
                          return item.name;
                        })
                      )
                    ),
                    element(
                      "td",
                      { className: "px-3 py-2" },
                      element(
                        "select",
                        {
                          className: cellClass(hasError),
                          value: row.osFamilyId,
                          disabled: !config.canEdit,
                          onKeyDown: function (event) {
                            handleAssetCellKeyDown(event, row.id);
                          },
                          onChange: function (event) {
                            const familyId = event.target.value;
                            setAssetRows(function (currentRows) {
                              return currentRows.map(function (currentRow) {
                                if (currentRow.id !== row.id) {
                                  return currentRow;
                                }
                                return Object.assign({}, currentRow, {
                                  osFamilyId: familyId,
                                });
                              });
                            });
                          },
                        },
                        [element("option", { key: "empty", value: "" }, "None")].concat(
                          renderSelectOptions(lookups.osFamilies, "id", function (item) {
                            return item.label || item.name;
                          })
                        )
                      )
                    ),
                    element(
                      "td",
                      { className: "px-3 py-2" },
                      element("input", {
                        className: cellClass(hasError) + " min-w-24",
                        value: row.osVersion,
                        disabled: !config.canEdit || !row.osFamilyId,
                        onKeyDown: function (event) {
                          handleAssetCellKeyDown(event, row.id);
                        },
                        onChange: function (event) {
                          setAssetValue(row.id, "osVersion", event.target.value);
                        },
                        placeholder: "23H2 / 22.04",
                      })
                    ),
                    element(
                      "td",
                      { className: "px-3 py-2" },
                      renderSaveButton(saving, function () {
                        saveAssetRow(row.id);
                      })
                    )
                  ),
                  rowError ? renderRowError("asset-error-" + row.id, 8, rowError) : null,
                  isExpanded
                    ? element(
                        "tr",
                        { key: "asset-expanded-" + row.id },
                        element(
                          "td",
                          { colSpan: 8, className: "bg-slate-50 px-3 py-3" },
                          renderNetworkHierarchy(row)
                        )
                      )
                    : null
                );
              })
            )
          )
        )
      );
    }

    function renderInterfaceView() {
      return element(
        "div",
        null,
        config.canEdit
          ? element(
              "div",
              { className: "mb-4 rounded border border-slate-200 bg-slate-50 p-3" },
              element("p", { className: "mb-2 text-xs font-semibold uppercase tracking-wide text-slate-600" }, iconLabel(icon("clipboardPaste", { size: 14 }), "Interface Bulk Paste")),
              element(
                "p",
                { className: "mb-2 text-xs text-slate-500" },
                "Format: interface_id, port_id, mac, network_id, ip, status, hostname (TAB-separated)."
              ),
              element("textarea", {
                className: "mb-2 h-24 w-full rounded border border-slate-300 p-2 text-xs",
                value: bulkTextInterface,
                onChange: function (event) {
                  setBulkTextInterface(event.target.value);
                },
                placeholder: "7\t12\taa:bb:cc:dd:ee:ff\t1\t10.0.0.15\tSTATIC\tpc-01",
              }),
              element(
                "div",
                { className: "flex items-center gap-2" },
                element(
                  "button",
                  {
                    type: "button",
                    className: "rounded bg-slate-900 px-3 py-1 text-xs font-medium text-white",
                    onClick: submitInterfaceBulkPaste,
                  },
                  "Apply Bulk"
                ),
                bulkInfoInterface ? element("span", { className: "text-xs text-slate-600" }, bulkInfoInterface) : null
              )
            )
          : null,
        element(
          "div",
          { className: "overflow-x-auto" },
          element(
            "table",
            { className: "min-w-full divide-y divide-slate-200 text-sm" },
            element(
              "thead",
              { className: "bg-slate-50" },
              element(
                "tr",
                null,
                ["Asset", "Port", "Identifier", "MAC", "Network", "IP", "IP Status", "Hostname", "Active", "IP History", ""].map(function (label, index) {
                  return element(
                    "th",
                    { key: "iface-th-" + index, className: "px-3 py-2 text-left font-medium text-slate-600" },
                    label
                  );
                })
              )
            ),
            element(
              "tbody",
              { className: "divide-y divide-slate-200" },
              interfaceRows.map(function (row) {
                const rowError = interfaceErrors[row.id];
                const hasError = !!rowError;
                const saving = savingInterfaceIds.indexOf(row.id) !== -1;
                const assetPorts = portsByAsset[String(row.assetId)] || [];
                const historyText = row.ipHistory
                  .map(function (ipEntry) {
                    const state = ipEntry.active ? "active" : "inactive";
                    return ipEntry.address + " (" + ipEntry.network.name + ", " + state + ")";
                  })
                  .join("; ");

                return element(
                  React.Fragment,
                  { key: row.id },
                  element(
                    "tr",
                    null,
                    element("td", { className: "px-3 py-2 font-medium text-slate-900" }, row.assetName),
                    element(
                      "td",
                      { className: "px-3 py-2" },
                      element(
                        "select",
                        {
                          className: cellClass(hasError) + " min-w-36",
                          value: row.portId,
                          disabled: !config.canEdit,
                          onKeyDown: function (event) {
                            handleInterfaceCellKeyDown(event, row.id);
                          },
                          onChange: function (event) {
                            setInterfaceValue(row.id, "portId", event.target.value);
                          },
                        },
                        [element("option", { key: "none", value: "" }, "Unassigned")].concat(
                          renderSelectOptions(assetPorts, "id", function (item) {
                            return item.name + " (" + item.port_kind + ")";
                          })
                        )
                      )
                    ),
                    element(
                      "td",
                      { className: "px-3 py-2" },
                      element(
                        "div",
                        { className: "flex items-center gap-1.5" },
                        interfaceKindIcon(row.kind, 15),
                        element("input", {
                        className: cellClass(hasError) + " min-w-32",
                        value: row.identifier,
                        disabled: !config.canEdit,
                        onKeyDown: function (event) {
                          handleInterfaceCellKeyDown(event, row.id);
                        },
                        onChange: function (event) {
                          setInterfaceValue(row.id, "identifier", event.target.value);
                        },
                      })
                      )
                    ),
                    element(
                      "td",
                      { className: "px-3 py-2" },
                      element("input", {
                        className: cellClass(hasError) + " min-w-40",
                        value: row.macAddress,
                        disabled: !config.canEdit,
                        onKeyDown: function (event) {
                          handleInterfaceCellKeyDown(event, row.id);
                        },
                        onChange: function (event) {
                          setInterfaceValue(row.id, "macAddress", event.target.value);
                        },
                        placeholder: "aa:bb:cc:dd:ee:ff",
                      })
                    ),
                    element(
                      "td",
                      { className: "px-3 py-2" },
                      element(
                        "select",
                        {
                          className: cellClass(hasError) + " min-w-40",
                          value: row.networkId,
                          disabled: !config.canEdit,
                          onKeyDown: function (event) {
                            handleInterfaceCellKeyDown(event, row.id);
                          },
                          onChange: function (event) {
                            setInterfaceValue(row.id, "networkId", event.target.value);
                          },
                        },
                        [element("option", { key: "empty", value: "" }, "None")].concat(
                          renderSelectOptions(lookups.networks, "id", function (item) {
                            return item.name + " (" + item.cidr + ")";
                          })
                        )
                      )
                    ),
                    element(
                      "td",
                      { className: "px-3 py-2" },
                      element("input", {
                        className: cellClass(hasError) + " min-w-32",
                        value: row.ipAddress,
                        disabled: !config.canEdit,
                        onKeyDown: function (event) {
                          handleInterfaceCellKeyDown(event, row.id);
                        },
                        onChange: function (event) {
                          setInterfaceValue(row.id, "ipAddress", event.target.value);
                        },
                        placeholder: "10.0.0.15",
                      })
                    ),
                    element(
                      "td",
                      { className: "px-3 py-2" },
                      element(
                        "select",
                        {
                          className: cellClass(hasError),
                          value: row.ipStatus,
                          disabled: !config.canEdit,
                          onKeyDown: function (event) {
                            handleInterfaceCellKeyDown(event, row.id);
                          },
                          onChange: function (event) {
                            setInterfaceValue(row.id, "ipStatus", event.target.value);
                          },
                        },
                        ["STATIC", "DHCP_RESERVED", "DHCP_DYNAMIC", "DEPRECATED"].map(function (status) {
                          return element("option", { key: status, value: status }, status);
                        })
                      )
                    ),
                    element(
                      "td",
                      { className: "px-3 py-2" },
                      element("input", {
                        className: cellClass(hasError) + " min-w-32",
                        value: row.hostname,
                        disabled: !config.canEdit,
                        onKeyDown: function (event) {
                          handleInterfaceCellKeyDown(event, row.id);
                        },
                        onChange: function (event) {
                          setInterfaceValue(row.id, "hostname", event.target.value);
                        },
                      })
                    ),
                    element(
                      "td",
                      { className: "px-3 py-2" },
                      element("input", {
                        type: "checkbox",
                        checked: row.active,
                        disabled: !config.canEdit,
                        onChange: function (event) {
                          setInterfaceValue(row.id, "active", event.target.checked);
                        },
                      })
                    ),
                    element(
                      "td",
                      { className: "px-3 py-2 text-xs text-slate-600" },
                      historyText
                        ? iconLabel(icon("history", { size: 13, className: "text-slate-400" }), historyText)
                        : "-"
                    ),
                    element(
                      "td",
                      { className: "px-3 py-2" },
                      renderSaveButton(saving, function () {
                        saveInterfaceRow(row.id);
                      })
                    )
                  ),
                  rowError ? renderRowError("iface-error-" + row.id, 11, rowError) : null
                );
              })
            )
          )
        )
      );
    }

    if (globalError) {
      return element(
        "div",
        { className: "rounded border border-red-200 bg-red-50 p-3 text-sm text-red-700" },
        iconLabel(icon("circleAlert", { size: 16 }), globalError)
      );
    }

    return element(
      "div",
      null,
      element(
        "div",
        { className: "mb-4 flex items-center gap-2" },
        element(
          "button",
          {
            type: "button",
            className:
              "rounded border px-3 py-1 text-sm " +
              (activeView === "asset"
                ? "border-slate-900 bg-slate-900 text-white"
                : "border-slate-300 bg-white text-slate-700"),
            onClick: function () {
              setActiveView("asset");
            },
          },
          iconLabel(icon("monitor", { size: 14 }), "Asset View")
        ),
        element(
          "button",
          {
            type: "button",
            className:
              "rounded border px-3 py-1 text-sm " +
              (activeView === "interface"
                ? "border-slate-900 bg-slate-900 text-white"
                : "border-slate-300 bg-white text-slate-700"),
            onClick: function () {
              setActiveView("interface");
            },
          },
          iconLabel(icon("network", { size: 14 }), "Interface View")
        ),
        element(
          "button",
          {
            type: "button",
            className: "ml-auto rounded border border-slate-300 px-3 py-1 text-xs",
            onClick: function () {
              reloadAll().catch(function () {
                setGlobalError("Reload failed.");
              });
            },
          },
          iconLabel(icon("refresh", { size: 13 }), "Reload")
        )
      ),
      activeView === "asset" ? renderAssetView() : renderInterfaceView()
    );
  }

  ReactDOM.createRoot(mountNode).render(element(OverviewApp));
})();
