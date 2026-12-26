/**
 * MMS Web Dashboard Frontend Application Logic with RBAC Control
 */
document.addEventListener("DOMContentLoaded", () => {
    // Initialize API Client pointing to Flask API Server (HTTPS)
    const client = new MMSDashboardClient();

    // UI Elements
    const sessionBadge = document.getElementById("session-badge");
    const roleText = document.getElementById("role-text");
    const usernameDisplay = document.getElementById("username-display");
    const authActionBtn = document.getElementById("auth-action-btn");
    const switchRoleBtn = document.getElementById("switch-role-btn");

    const rbacTitle = document.getElementById("rbac-title");
    const rbacDesc = document.getElementById("rbac-desc");

    const tabBtns = document.querySelectorAll(".tab-btn");
    const tabContents = document.querySelectorAll(".tab-content");
    const tabDownloadBtn = document.getElementById("tab-download-btn");
    const tabAdminBtn = document.getElementById("tab-admin-btn");

    // Modals
    const authModal = document.getElementById("auth-modal");
    const closeModalBtn = document.getElementById("close-modal-btn");
    const modalTabLogin = document.getElementById("modal-tab-login");
    const modalTabGuest = document.getElementById("modal-tab-guest");
    const loginForm = document.getElementById("login-form");
    const guestForm = document.getElementById("guest-form");
    const guestLoginBtn = document.getElementById("guest-login-btn");
    const authErrorMsg = document.getElementById("auth-error-msg");

    // Form & Buttons
    const fetchDataBtn = document.getElementById("fetch-data-btn");
    const dataOutput = document.getElementById("data-output");
    const dataStatusTag = document.getElementById("data-status-tag");

    const fetchMeta2Btn = document.getElementById("fetch-meta2-btn");
    const fetchMeta1Btn = document.getElementById("fetch-meta1-btn");
    const metaOutput = document.getElementById("meta-output");

    const downloadSubmitBtn = document.getElementById("download-submit-btn");
    const downloadOutput = document.getElementById("download-output");

    const createUserForm = document.getElementById("create-user-form");
    const userTableBody = document.getElementById("user-table-body");
    const refreshUsersBtn = document.getElementById("refresh-users-btn");

    // Health Monitoring Elements
    const healthResource = document.getElementById("health-resource");
    const fetchHealthBtn = document.getElementById("fetch-health-btn");
    const refreshSummaryBtn = document.getElementById("refresh-summary-btn");
    const healthOutput = document.getElementById("health-output");
    const healthStatusTag = document.getElementById("health-status-tag");
    const healthSummaryCard = document.getElementById("health-summary-card");
    const healthSummaryMetrics = document.getElementById("health-summary-metrics");
    const healthSummaryTbody = document.getElementById("health-summary-tbody");
    const healthSummaryBadge = document.getElementById("health-summary-badge");

    // 1. Update UI based on RBAC Role
    function updateRBACState() {
        const role = client.role || "guest";
        const username = client.username || "Tamu";

        sessionBadge.className = "badge";
        usernameDisplay.textContent = username;

        if (role === "admin") {
            sessionBadge.classList.add("badge-admin");
            roleText.textContent = "ADMINISTRATOR";
            rbacTitle.textContent = `Akses Terbuka: Administrator (${username})`;
            rbacDesc.textContent = "Anda memiliki hak akses penuh: Pengaksesan Data, Inspeksi Metadata, Unduh Dataset, dan Panel Manajemen Akun Pengguna.";

            tabDownloadBtn.classList.remove("disabled");
            tabAdminBtn.classList.remove("disabled");
            authActionBtn.textContent = "Keluar (Logout)";
        } else if (["user", "operator", "analyst"].includes(role)) {
            sessionBadge.classList.add("badge-user");
            roleText.textContent = role.toUpperCase();
            rbacTitle.textContent = `Hak Akses: Pengguna Terdaftar (${username} - ${role})`;
            rbacDesc.textContent = "Anda dapat melihat data, mengecek metadata, dan mengunduh dataset. Fitur Manajemen Pengguna khusus untuk Admin.";

            tabDownloadBtn.classList.remove("disabled");
            tabAdminBtn.classList.add("disabled");
            authActionBtn.textContent = "Keluar (Logout)";

            if (document.getElementById("admin-tab").classList.contains("active")) {
                switchTab("data-tab");
            }
        } else {
            // Guest / Public Access
            sessionBadge.classList.add("badge-guest");
            roleText.textContent = "TAMU PUBLIK";
            rbacTitle.textContent = "Hak Akses: Tamu Publik (Public Access)";
            rbacDesc.textContent = "Anda dapat melihat data & metadata. Untuk fitur unduh dan manajemen pengguna, silakan login sebagai Pengguna Terdaftar atau Admin.";

            tabDownloadBtn.classList.add("disabled");
            tabAdminBtn.classList.add("disabled");
            authActionBtn.textContent = "Masuk / Auth";

            if (document.getElementById("download-tab").classList.contains("active") || 
                document.getElementById("admin-tab").classList.contains("active")) {
                switchTab("data-tab");
            }
        }
    }

    // 2. Tab Navigation Switcher
    function switchTab(targetTabId) {
        tabBtns.forEach(btn => {
            if (btn.getAttribute("data-tab") === targetTabId) {
                if (btn.classList.contains("disabled")) return;
                btn.classList.add("active");
            } else {
                btn.classList.remove("active");
            }
        });

        tabContents.forEach(content => {
            if (content.id === targetTabId) {
                content.classList.add("active");
            } else {
                content.classList.remove("active");
            }
        });

        if (targetTabId === "admin-tab" && client.role === "admin") {
            loadAdminUserList();
        }

        if (targetTabId === "health-tab") {
            const res = healthResource ? healthResource.value : "summary";
            loadHealthData(res);
        }
    }

    tabBtns.forEach(btn => {
        btn.addEventListener("click", () => {
            if (btn.classList.contains("disabled")) return;
            switchTab(btn.getAttribute("data-tab"));
        });
    });

    // 3. Modal Handlers
    authActionBtn.addEventListener("click", () => {
        if (client.accessToken && client.role !== "guest") {
            client.logout();
            updateRBACState();
            alert("Anda telah keluar dari akun.");
        } else {
            openAuthModal();
        }
    });

    switchRoleBtn.addEventListener("click", openAuthModal);
    closeModalBtn.addEventListener("click", closeAuthModal);

    function openAuthModal() {
        authErrorMsg.textContent = "";
        authModal.classList.add("active");
    }

    function closeAuthModal() {
        authModal.classList.remove("active");
    }

    modalTabLogin.addEventListener("click", () => {
        modalTabLogin.className = "btn btn-primary";
        modalTabGuest.className = "btn btn-outline";
        loginForm.style.display = "block";
        guestForm.style.display = "none";
    });

    modalTabGuest.addEventListener("click", () => {
        modalTabGuest.className = "btn btn-primary";
        modalTabLogin.className = "btn btn-outline";
        guestForm.style.display = "block";
        loginForm.style.display = "none";
    });

    // 4. Login Submission
    loginForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        authErrorMsg.textContent = "Proses login...";
        const username = document.getElementById("login-username").value;
        const password = document.getElementById("login-password").value;

        try {
            await client.loginUser(username, password);
            updateRBACState();
            closeAuthModal();
        } catch (err) {
            authErrorMsg.textContent = err.message;
        }
    });

    guestLoginBtn.addEventListener("click", async () => {
        authErrorMsg.textContent = "Proses membuat sesi tamu...";
        try {
            await client.loginGuest("browser_" + Math.random().toString(36).substring(7));
            updateRBACState();
            closeAuthModal();
        } catch (err) {
            authErrorMsg.textContent = err.message;
        }
    });

    // 5. Fetch Data API with AbortController & Auto-Chunking
    const cancelDataBtn = document.getElementById("cancel-data-btn");
    const autoChunkCheck = document.getElementById("auto-chunk-check");
    let currentAbortController = null;

    if (cancelDataBtn) {
        cancelDataBtn.addEventListener("click", () => {
            if (currentAbortController) {
                currentAbortController.abort();
                dataStatusTag.textContent = "Dibatalkan (Aborted)";
                dataOutput.textContent = "[INFO] Permintaan data dibatalkan oleh pengguna.";
                if (cancelDataBtn) cancelDataBtn.style.display = "none";
                fetchDataBtn.disabled = false;
            }
        });
    }

    fetchDataBtn.addEventListener("click", async () => {
        // Cancel any existing pending request first
        if (currentAbortController) {
            currentAbortController.abort();
        }

        currentAbortController = new AbortController();
        if (cancelDataBtn) cancelDataBtn.style.display = "inline-block";
        fetchDataBtn.disabled = true;

        dataStatusTag.textContent = "Mengambil data...";
        dataOutput.textContent = "Loading...";

        const params = {
            datatype: document.getElementById("data-datatype").value,
            dataname: document.getElementById("data-dataname").value,
        };

        const v = document.getElementById("data-var").value;
        const l = document.getElementById("data-level").value;
        const sDate = document.getElementById("data-startdate") ? document.getElementById("data-startdate").value : null;
        const eDate = document.getElementById("data-enddate") ? document.getElementById("data-enddate").value : null;

        if (v) params.var = v;
        if (l) params.level = l;
        if (sDate) params.startdate = sDate;
        if (eDate) params.enddate = eDate;

        try {
            let result;
            const useChunking = autoChunkCheck ? autoChunkCheck.checked : true;

            if (useChunking && sDate && eDate) {
                result = await client.getDataChunked(params, 14, (prog) => {
                    dataStatusTag.textContent = `Chunk ${prog.currentChunk}/${prog.totalChunks} (${prog.percent}%)`;
                    dataOutput.textContent = `[AUTO-CHUNKING] Mengambil data rentang ${prog.startDate} s.d. ${prog.endDate} (${prog.percent}% selesai)...`;
                }, { signal: currentAbortController.signal });
            } else {
                result = await client.getData(params, { signal: currentAbortController.signal });
            }

            if (result && result.status === "processing" && result.job_id) {
                dataStatusTag.textContent = `Job Latar Belakang (Job ID: ${result.job_id})`;
                dataOutput.textContent = JSON.stringify(result, null, 2);
            } else {
                dataStatusTag.textContent = "Sukses (200 OK)";
                dataOutput.textContent = typeof result === "object" ? JSON.stringify(result, null, 2) : result;
            }
        } catch (err) {
            if (err.name === "AbortError") {
                dataStatusTag.textContent = "Dibatalkan";
                dataOutput.textContent = "[INFO] Request data dibatalkan.";
            } else {
                dataStatusTag.textContent = "Error";
                dataOutput.textContent = `[ERROR] ${err.message}`;
            }
        } finally {
            fetchDataBtn.disabled = false;
            if (cancelDataBtn) cancelDataBtn.style.display = "none";
            currentAbortController = null;
        }
    });

    // 6. Metadata Inspector
    fetchMeta2Btn.addEventListener("click", async () => {
        metaOutput.textContent = "Mengambil Metadata 2...";
        try {
            const result = await client.getMetadata2({
                datatype: document.getElementById("meta-datatype").value,
                dataname: document.getElementById("meta-dataname").value
            });
            metaOutput.textContent = JSON.stringify(result, null, 2);
        } catch (err) {
            metaOutput.textContent = `[ERROR] ${err.message}`;
        }
    });

    fetchMeta1Btn.addEventListener("click", async () => {
        metaOutput.textContent = "Mengambil Metadata 1...";
        try {
            const result = await client.getMetadata1({
                datatype: document.getElementById("meta-datatype").value,
                dataname: document.getElementById("meta-dataname").value
            });
            metaOutput.textContent = JSON.stringify(result, null, 2);
        } catch (err) {
            metaOutput.textContent = `[ERROR] ${err.message}`;
        }
    });

    // 7. Download Data (User & Admin Only)
    downloadSubmitBtn.addEventListener("click", async () => {
        if (!["admin", "user", "operator", "analyst"].includes(client.role)) {
            alert("Akses ditolak: Fitur unduh hanya untuk Pengguna Terdaftar / Admin.");
            return;
        }

        downloadOutput.textContent = "Mengunduh payload...";
        try {
            const result = await client.downloadData({
                datatype: document.getElementById("dl-datatype").value,
                dataname: document.getElementById("dl-dataname").value,
                format: document.getElementById("dl-format").value
            });
            downloadOutput.textContent = typeof result === "object" ? JSON.stringify(result, null, 2) : result;
        } catch (err) {
            downloadOutput.textContent = `[ERROR] ${err.message}`;
        }
    });

    // 8. Admin User Account Management Panel
    async function loadAdminUserList() {
        userTableBody.innerHTML = `<tr><td colspan="5">Mengambil daftar akun pengguna...</td></tr>`;
        try {
            const res = await client.adminListUsers();
            const users = res.users || [];
            userTableBody.innerHTML = "";

            users.forEach(u => {
                const tr = document.createElement("tr");
                tr.innerHTML = `
                    <td>${u.id}</td>
                    <td><strong>${u.username}</strong></td>
                    <td><span class="badge ${u.role === 'admin' ? 'badge-admin' : 'badge-user'}">${u.role}</span></td>
                    <td>${u.is_active ? '<span style="color:var(--success)">Aktif</span>' : '<span style="color:var(--danger)">Nonaktif</span>'}</td>
                    <td>
                        ${u.username !== 'admin' ? `<button class="btn btn-danger delete-user-btn" data-username="${u.username}" style="padding: 0.25rem 0.6rem; font-size: 0.75rem;">Hapus</button>` : '<span style="font-size:0.75rem; color:var(--text-muted)">System Root</span>'}
                    </td>
                `;
                userTableBody.appendChild(tr);
            });

            // Bind Delete Buttons
            document.querySelectorAll(".delete-user-btn").forEach(btn => {
                btn.addEventListener("click", async (e) => {
                    const targetUsername = e.target.getAttribute("data-username");
                    if (confirm(`Apakah Anda yakin ingin menghapus akun '${targetUsername}'?`)) {
                        try {
                            await client.adminDeleteUser(targetUsername);
                            loadAdminUserList();
                        } catch (err) {
                            alert("Gagal menghapus user: " + err.message);
                        }
                    }
                });
            });

        } catch (err) {
            userTableBody.innerHTML = `<tr><td colspan="5" style="color:var(--danger)">Error: ${err.message}</td></tr>`;
        }
    }

    createUserForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const username = document.getElementById("new-user-name").value;
        const password = document.getElementById("new-user-pass").value;
        const role = document.getElementById("new-user-role").value;

        try {
            await client.adminCreateUser(username, password, role);
            alert(`Berhasil membuat akun '${username}' dengan role '${role}'!`);
            createUserForm.reset();
            loadAdminUserList();
        } catch (err) {
            alert("Gagal membuat akun: " + err.message);
        }
    });

    refreshUsersBtn.addEventListener("click", loadAdminUserList);

    // 8. Health & Monitoring Data Logic
    async function loadHealthData(resource = "summary") {
        if (!healthOutput) return;
        healthStatusTag.textContent = "Mengambil data health...";
        healthOutput.textContent = "Memuat data dari server backend...";

        try {
            const data = await client.getHealth(resource);
            healthStatusTag.textContent = `Status: ${data.status || 'OK'} (${new Date().toLocaleTimeString()})`;
            healthOutput.textContent = JSON.stringify(data, null, 2);

            // Render summary visual cards and table if viewing summary
            if (resource === "summary" && Array.isArray(data.data)) {
                renderHealthSummary(data);
            }
        } catch (err) {
            healthStatusTag.textContent = "Gagal memuat status";
            healthOutput.textContent = `[ERROR] ${err.message}`;
        }
    }

    function renderHealthSummary(summaryData) {
        if (!healthSummaryCard || !healthSummaryTbody) return;
        healthSummaryCard.style.display = "block";

        const items = summaryData.data || [];
        const totalResources = items.length;
        const availableCount = items.filter(i => (i.file_status || "").toUpperCase() === "AVAILABLE").length;
        const totalRecordsSum = items.reduce((acc, curr) => acc + (parseInt(curr.total_records) || 0), 0);

        if (healthSummaryBadge) {
            healthSummaryBadge.textContent = `${availableCount}/${totalResources} TERSEDIA`;
            healthSummaryBadge.className = availableCount === totalResources ? "badge badge-available" : "badge badge-warning";
        }

        if (healthSummaryMetrics) {
            healthSummaryMetrics.innerHTML = `
                <div class="health-metric-card">
                    <span class="health-metric-title">Total Sumber Data</span>
                    <span class="health-metric-value">${totalResources}</span>
                </div>
                <div class="health-metric-card">
                    <span class="health-metric-title">Status Tersedia</span>
                    <span class="health-metric-value" style="color: var(--success);">${availableCount}</span>
                </div>
                <div class="health-metric-card">
                    <span class="health-metric-title">Total Records Data</span>
                    <span class="health-metric-value">${totalRecordsSum.toLocaleString()}</span>
                </div>
            `;
        }

        healthSummaryTbody.innerHTML = items.map(item => {
            const isAvail = (item.file_status || "").toUpperCase() === "AVAILABLE";
            const badgeClass = isAvail ? "badge-available" : "badge-unavailable";
            const resourceSubpath = (item.endpoint || "").replace(/^\/health\//, "");
            return `
                <tr>
                    <td><strong>${item.category || '-'}</strong></td>
                    <td>${item.resource || '-'}</td>
                    <td><span class="badge ${badgeClass}">${item.file_status || 'UNKNOWN'}</span></td>
                    <td>${item.total_records || '0'}</td>
                    <td><code style="font-size:0.8rem; color:var(--accent);">${item.endpoint || '-'}</code></td>
                    <td>
                        <button class="btn btn-outline btn-inspect-health" data-resource="${resourceSubpath}" style="font-size:0.75rem; padding:0.25rem 0.6rem;">
                            Inspeksi Detail
                        </button>
                    </td>
                </tr>
            `;
        }).join("");

        // Attach event listeners to detail inspection buttons
        document.querySelectorAll(".btn-inspect-health").forEach(btn => {
            btn.addEventListener("click", () => {
                const res = btn.getAttribute("data-resource");
                if (healthResource) {
                    healthResource.value = res;
                }
                loadHealthData(res);
            });
        });
    }

    if (fetchHealthBtn) {
        fetchHealthBtn.addEventListener("click", () => {
            const res = healthResource ? healthResource.value : "summary";
            loadHealthData(res);
        });
    }

    if (refreshSummaryBtn) {
        refreshSummaryBtn.addEventListener("click", () => {
            if (healthResource) healthResource.value = "summary";
            loadHealthData("summary");
        });
    }

    // Initial RBAC setup
    updateRBACState();
});
