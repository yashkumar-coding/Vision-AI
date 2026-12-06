(() => {
    const app = document.querySelector("#app");
    if (!app) return;

    const elements = {
        sidebar: document.querySelector("#sidebar"),
        sidebarToggle: document.querySelector("#sidebar-toggle"),
        newChat: document.querySelector("#new-chat"),
        historySearch: document.querySelector("#history-search"),
        conversationList: document.querySelector("#conversation-list"),
        conversationTitle: document.querySelector("#conversation-title"),
        welcome: document.querySelector("#welcome-screen"),
        messageList: document.querySelector("#message-list"),
        typing: document.querySelector("#typing-row"),
        form: document.querySelector("#chat-form"),
        input: document.querySelector("#message-input"),
        send: document.querySelector("#send-button"),
        imageInput: document.querySelector("#image-input"),
        attach: document.querySelector("#attach-image"),
        preview: document.querySelector("#attachment-preview"),
        previewImage: document.querySelector("#preview-image"),
        previewName: document.querySelector("#preview-name"),
        previewSize: document.querySelector("#preview-size"),
        removeImage: document.querySelector("#remove-image"),
        error: document.querySelector("#request-error"),
        errorText: document.querySelector("#request-error-text"),
        retry: document.querySelector("#retry-response"),
        settings: document.querySelector("#settings-dialog"),
        toastRegion: document.querySelector("#toast-region"),
        themeSelect: document.querySelector("#theme-select"),
    };

    let activeConversationId = null;
    let selectedFile = null;
    let maxImageBytes = 10 * 1024 * 1024;
    let sending = false;
    let conversations = [];
    let previewUrl = null;

    class RequestError extends Error {
        constructor(message, status, messageSaved = false) {
            super(message);
            this.status = status;
            this.messageSaved = messageSaved;
        }
    }

    async function request(url, options = {}) {
        const response = await fetch(url, {
            credentials: "same-origin",
            ...options,
        });
        if (response.status === 401) {
            window.location.assign("/login");
            throw new RequestError("Your session has expired. Sign in again.", 401);
        }
        if (response.status === 204) return null;

        const contentType = response.headers.get("content-type") || "";
        const payload = contentType.includes("application/json")
            ? await response.json()
            : null;
        if (!response.ok) {
            throw new RequestError(
                payload?.detail || "The request could not be completed.",
                response.status,
                payload?.message_saved === true,
            );
        }
        return payload;
    }

    function showToast(message) {
        const toast = document.createElement("div");
        toast.className = "toast";
        toast.textContent = message;
        elements.toastRegion.append(toast);
        window.setTimeout(() => toast.remove(), 3200);
    }

    function showError(message, canRetry = false) {
        elements.errorText.textContent = message;
        elements.retry.hidden = !canRetry;
        elements.error.hidden = false;
    }

    function clearError() {
        elements.error.hidden = true;
        elements.errorText.textContent = "";
        elements.retry.hidden = true;
    }

    function setBusy(busy) {
        sending = busy;
        elements.typing.hidden = !busy;
        elements.send.disabled = busy || (!elements.input.value.trim() && !selectedFile);
        elements.input.disabled = busy;
        elements.attach.disabled = busy;
        elements.input.setAttribute("aria-busy", String(busy));
        if (busy) {
            elements.messageList.scrollTop = elements.messageList.scrollHeight;
            document.querySelector("#conversation-stage").scrollTo({
                top: document.querySelector("#conversation-stage").scrollHeight,
                behavior: "smooth",
            });
        }
    }

    function updateSendButton() {
        elements.send.disabled = sending || (!elements.input.value.trim() && !selectedFile);
    }

    function formatDate(dateString) {
        if (!dateString) return "";
        const date = new Date(dateString);
        if (Number.isNaN(date.getTime())) return "";
        const now = new Date();
        const sameDay = date.toDateString() === now.toDateString();
        return sameDay
            ? date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
            : date.toLocaleDateString([], { month: "short", day: "numeric" });
    }

    function renderConversationList() {
        const query = elements.historySearch.value.trim().toLowerCase();
        const visible = conversations.filter((conversation) =>
            conversation.title.toLowerCase().includes(query),
        );
        elements.conversationList.replaceChildren();

        if (!visible.length) {
            const empty = document.createElement("p");
            empty.className = "history-empty";
            empty.textContent = query ? "No matching conversations." : "Your conversations will appear here.";
            elements.conversationList.append(empty);
            return;
        }

        for (const conversation of visible) {
            const item = document.createElement("div");
            item.className = "conversation-item";
            if (conversation.id === activeConversationId) item.classList.add("is-active");
            item.dataset.id = String(conversation.id);

            const open = document.createElement("button");
            open.className = "conversation-open";
            open.type = "button";
            open.dataset.action = "open";
            open.dataset.id = String(conversation.id);
            open.title = conversation.title;

            const icon = document.createElement("span");
            icon.className = "conversation-icon";
            icon.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 11.5a7.5 7.5 0 0 1-7.5 7.5H5l1.8-3A7.5 7.5 0 1 1 20 11.5Z"></path></svg>';
            const title = document.createElement("span");
            title.className = "conversation-label";
            title.textContent = conversation.title;
            const time = document.createElement("small");
            time.textContent = formatDate(conversation.updated_at);
            open.append(icon, title, time);

            const actions = document.createElement("span");
            actions.className = "conversation-actions";
            const rename = createConversationAction("Rename conversation", "rename", conversation.id, "···");
            const remove = createConversationAction("Delete conversation", "delete", conversation.id, "×");
            actions.append(rename, remove);
            item.append(open, actions);
            elements.conversationList.append(item);
        }
    }

    function createConversationAction(label, action, id, text) {
        const button = document.createElement("button");
        button.className = `conversation-action ${action}`;
        button.type = "button";
        button.title = label;
        button.setAttribute("aria-label", label);
        button.dataset.action = action;
        button.dataset.id = String(id);
        button.textContent = text;
        return button;
    }

    async function refreshConversations() {
        conversations = await request("/api/conversations");
        renderConversationList();
    }

    async function createConversation() {
        const conversation = await request("/api/conversations", { method: "POST" });
        activeConversationId = conversation.id;
        renderConversation(conversation);
        await refreshConversations();
        elements.input.focus();
        elements.sidebar.classList.remove("sidebar-open");
    }

    function renderMessage(message, isLatestAssistant) {
        const row = document.createElement("article");
        row.className = `message-row ${message.role === "user" ? "from-user" : "from-ai"}`;
        row.dataset.messageId = String(message.id);

        const avatar = document.createElement("div");
        avatar.className = "message-avatar";
        avatar.textContent = message.role === "user"
            ? (app.dataset.user || "Y").charAt(0).toUpperCase()
            : "V";

        const content = document.createElement("div");
        content.className = "message-main";
        const meta = document.createElement("div");
        meta.className = "message-meta";
        const author = document.createElement("strong");
        author.textContent = message.role === "user" ? (app.dataset.user || "You") : "VISION AI";
        const time = document.createElement("time");
        time.textContent = formatDate(message.created_at);
        meta.append(author, time);

        const bubble = document.createElement("div");
        bubble.className = "message-bubble";
        if (message.role === "user") {
            const text = document.createElement("p");
            text.className = "message-text";
            text.textContent = message.text;
            bubble.append(text);
        } else {
            const body = document.createElement("div");
            body.className = "markdown-body";
            body.innerHTML = message.html || "";
            bubble.append(body);
            addCodeCopyButtons(body);
        }

        if (message.image_url) {
            const image = document.createElement("img");
            image.className = "message-image";
            image.src = message.image_url;
            image.alt = "Image attached to this message";
            image.loading = "lazy";
            bubble.append(image);
        }
        content.append(meta, bubble);

        if (message.role !== "user") {
            const actions = document.createElement("div");
            actions.className = "message-actions";
            const copy = document.createElement("button");
            copy.type = "button";
            copy.dataset.action = "copy";
            copy.dataset.text = message.text;
            copy.title = "Copy response";
            copy.setAttribute("aria-label", "Copy response");
            copy.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="8" y="8" width="12" height="12" rx="2"></rect><path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3"></path></svg>';
            actions.append(copy);
            if (isLatestAssistant) {
                const regenerate = document.createElement("button");
                regenerate.type = "button";
                regenerate.dataset.action = "regenerate";
                regenerate.title = "Regenerate response";
                regenerate.setAttribute("aria-label", "Regenerate response");
                regenerate.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 7v5h-5"></path><path d="M4.9 9A7.5 7.5 0 0 1 18 6l2 2M4 17v-5h5"></path><path d="M19.1 15A7.5 7.5 0 0 1 6 18l-2-2"></path></svg>';
                actions.append(regenerate);
            }
            content.append(actions);
        }

        row.append(avatar, content);
        return row;
    }

    function addCodeCopyButtons(root) {
        for (const block of root.querySelectorAll("pre")) {
            if (block.querySelector(".code-copy-button")) continue;
            const button = document.createElement("button");
            button.className = "code-copy-button";
            button.type = "button";
            button.textContent = "Copy";
            button.addEventListener("click", async () => {
                const code = block.querySelector("code")?.textContent || block.textContent;
                await copyText(code);
                button.textContent = "Copied";
                window.setTimeout(() => { button.textContent = "Copy"; }, 1400);
            });
            block.append(button);
        }
    }

    async function copyText(text) {
        try {
            await navigator.clipboard.writeText(text);
            showToast("Copied to clipboard");
        } catch {
            const temporary = document.createElement("textarea");
            temporary.value = text;
            temporary.style.position = "fixed";
            temporary.style.opacity = "0";
            document.body.append(temporary);
            temporary.select();
            document.execCommand("copy");
            temporary.remove();
            showToast("Copied to clipboard");
        }
    }

    function renderMessages(messages) {
        elements.messageList.replaceChildren();
        const lastAssistant = [...messages].reverse().find((message) => message.role !== "user");
        for (const message of messages) {
            elements.messageList.append(
                renderMessage(message, message.id === lastAssistant?.id),
            );
        }
        elements.welcome.hidden = messages.length > 0;
        requestAnimationFrame(() => {
            elements.messageList.scrollTop = elements.messageList.scrollHeight;
        });
    }

    async function openConversation(id, fetchData = true) {
        activeConversationId = Number(id);
        clearError();
        if (fetchData) {
            const conversation = await request(`/api/conversations/${activeConversationId}`);
            renderConversation(conversation);
        }
        renderConversationList();
        elements.sidebar.classList.remove("sidebar-open");
    }

    function renderConversation(conversation) {
        activeConversationId = conversation.id;
        elements.conversationTitle.textContent = conversation.title;
        renderMessages(conversation.messages || []);
        renderConversationList();
    }

    async function renameConversation(id) {
        const current = conversations.find((conversation) => conversation.id === Number(id));
        if (!current) return;
        const title = window.prompt("Rename conversation", current.title);
        if (title === null || !title.trim()) return;
        try {
            await request(`/api/conversations/${id}`, {
                method: "PATCH",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ title: title.trim() }),
            });
            await refreshConversations();
            if (activeConversationId === Number(id)) {
                elements.conversationTitle.textContent = title.trim();
            }
            showToast("Conversation renamed");
        } catch (error) {
            showToast(error.message);
        }
    }

    async function deleteConversation(id) {
        const current = conversations.find((conversation) => conversation.id === Number(id));
        if (!window.confirm(`Delete “${current?.title || "this conversation"}”?`)) return;
        try {
            await request(`/api/conversations/${id}`, { method: "DELETE" });
            if (activeConversationId === Number(id)) {
                activeConversationId = null;
                elements.messageList.replaceChildren();
                elements.welcome.hidden = false;
                elements.conversationTitle.textContent = "New conversation";
            }
            await refreshConversations();
            if (!activeConversationId && conversations.length) {
                await openConversation(conversations[0].id);
            }
            showToast("Conversation deleted");
        } catch (error) {
            showToast(error.message);
        }
    }

    async function sendMessage(event) {
        event.preventDefault();
        if (sending) return;
        const text = elements.input.value.trim();
        if (!text && !selectedFile) return;
        clearError();
        setBusy(true);

        try {
            if (!activeConversationId) await createConversation();
            const form = new FormData();
            form.set("message", text);
            if (selectedFile) form.set("image", selectedFile);
            await request(
                `/api/conversations/${activeConversationId}/messages`,
                { method: "POST", body: form },
            );
            elements.input.value = "";
            resetComposerHeight();
            clearSelectedImage();
            const conversation = await request(`/api/conversations/${activeConversationId}`);
            renderConversation(conversation);
            await refreshConversations();
        } catch (error) {
            if (error.messageSaved && activeConversationId) {
                elements.input.value = "";
                resetComposerHeight();
                clearSelectedImage();
                try {
                    const conversation = await request(`/api/conversations/${activeConversationId}`);
                    renderConversation(conversation);
                    await refreshConversations();
                } catch {
                    // Keep the original API failure visible if refreshing also fails.
                }
            }
            showError(error.message, error.messageSaved && error.status !== 401);
        } finally {
            setBusy(false);
            updateSendButton();
            elements.input.focus();
        }
    }

    async function regenerateResponse() {
        if (!activeConversationId || sending) return;
        clearError();
        setBusy(true);
        try {
            await request(`/api/conversations/${activeConversationId}/regenerate`, { method: "POST" });
            const conversation = await request(`/api/conversations/${activeConversationId}`);
            renderConversation(conversation);
            await refreshConversations();
            showToast("A new response is ready");
        } catch (error) {
            showError(error.message, false);
        } finally {
            setBusy(false);
            updateSendButton();
        }
    }

    function clearSelectedImage() {
        selectedFile = null;
        elements.imageInput.value = "";
        elements.preview.hidden = true;
        if (previewUrl) URL.revokeObjectURL(previewUrl);
        previewUrl = null;
        elements.previewImage.removeAttribute("src");
        updateSendButton();
    }

    function selectImage(file) {
        if (!file) return;
        if (file.size > maxImageBytes) {
            showError(`Image is too large. Maximum size is ${Math.round(maxImageBytes / 1024 / 1024)} MB.`);
            elements.imageInput.value = "";
            return;
        }
        const accepted = ["image/jpeg", "image/png", "image/webp", "image/bmp"];
        if (!accepted.includes(file.type)) {
            showError("Choose a JPG, PNG, WEBP, or BMP image.");
            elements.imageInput.value = "";
            return;
        }
        clearError();
        selectedFile = file;
        if (previewUrl) URL.revokeObjectURL(previewUrl);
        previewUrl = URL.createObjectURL(file);
        elements.previewImage.src = previewUrl;
        elements.previewName.textContent = file.name;
        elements.previewSize.textContent = `${(file.size / 1024).toFixed(0)} KB`;
        elements.preview.hidden = false;
        updateSendButton();
    }

    function resetComposerHeight() {
        elements.input.style.height = "auto";
    }

    async function loadSettings() {
        try {
            const settings = await request("/api/settings");
            maxImageBytes = settings.max_image_bytes;
            document.querySelector("#settings-model").textContent = settings.model;
            const status = document.querySelector("#settings-api-status");
            status.textContent = settings.ai_configured ? "Configured" : "Not configured";
            status.classList.toggle("status-offline", !settings.ai_configured);
            document.querySelector("#model-status").textContent = settings.ai_configured ? "KEY CONFIGURED" : "API KEY NEEDED";
            document.querySelector("#model-indicator").classList.toggle("is-offline", !settings.ai_configured);
        } catch (error) {
            document.querySelector("#model-status").textContent = "STATUS UNAVAILABLE";
            showToast(error.message);
        }
    }

    async function openSettings() {
        await loadSettings();
        if (elements.settings.showModal) elements.settings.showModal();
        else elements.settings.setAttribute("open", "");
    }

    async function clearAllConversations() {
        if (!window.confirm("Delete all saved conversations? This cannot be undone.")) return;
        try {
            await request("/api/conversations", { method: "DELETE" });
            conversations = [];
            activeConversationId = null;
            renderConversationList();
            elements.messageList.replaceChildren();
            elements.welcome.hidden = false;
            elements.conversationTitle.textContent = "New conversation";
            elements.settings.close();
            showToast("Conversation history cleared");
        } catch (error) {
            showToast(error.message);
        }
    }

    elements.newChat.addEventListener("click", async () => {
        try {
            await createConversation();
        } catch (error) {
            showToast(error.message);
        }
    });

    elements.conversationList.addEventListener("click", async (event) => {
        const button = event.target.closest("button[data-action]");
        if (!button) return;
        const { action, id } = button.dataset;
        if (action === "open") {
            try {
                await openConversation(id);
            } catch (error) {
                showToast(error.message);
            }
        } else if (action === "rename") {
            await renameConversation(id);
        } else if (action === "delete") {
            await deleteConversation(id);
        }
    });

    elements.historySearch.addEventListener("input", renderConversationList);
    elements.form.addEventListener("submit", sendMessage);
    elements.input.addEventListener("input", () => {
        elements.input.style.height = "auto";
        elements.input.style.height = `${Math.min(elements.input.scrollHeight, 190)}px`;
        updateSendButton();
    });
    elements.input.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
            event.preventDefault();
            elements.form.requestSubmit();
        }
    });
    elements.attach.addEventListener("click", () => elements.imageInput.click());
    elements.imageInput.addEventListener("change", () => selectImage(elements.imageInput.files?.[0]));
    elements.removeImage.addEventListener("click", clearSelectedImage);
    elements.retry.addEventListener("click", regenerateResponse);
    document.querySelector("#dismiss-error").addEventListener("click", clearError);

    elements.messageList.addEventListener("click", async (event) => {
        const button = event.target.closest("button[data-action]");
        if (!button) return;
        if (button.dataset.action === "copy") await copyText(button.dataset.text || "");
        if (button.dataset.action === "regenerate") await regenerateResponse();
    });

    document.querySelectorAll("[data-prompt]").forEach((button) => {
        button.addEventListener("click", () => {
            elements.input.value = button.dataset.prompt || "";
            elements.input.dispatchEvent(new Event("input"));
            elements.input.focus();
        });
    });

    document.querySelector("#open-settings").addEventListener("click", openSettings);
    document.querySelector("#open-settings-mobile").addEventListener("click", openSettings);
    document.querySelector("#clear-all-chats").addEventListener("click", clearAllConversations);
    elements.sidebarToggle.addEventListener("click", () => elements.sidebar.classList.toggle("sidebar-open"));
    elements.settings.addEventListener("click", (event) => {
        if (event.target === elements.settings) elements.settings.close();
    });

    const savedTheme = localStorage.getItem("vision-ai-theme") || "aurora";
    document.documentElement.dataset.theme = savedTheme;
    elements.themeSelect.value = savedTheme;
    elements.themeSelect.addEventListener("change", () => {
        document.documentElement.dataset.theme = elements.themeSelect.value;
        localStorage.setItem("vision-ai-theme", elements.themeSelect.value);
    });

    document.addEventListener("keydown", (event) => {
        const typing = event.target.matches("input, textarea, select, [contenteditable='true']");
        if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
            event.preventDefault();
            elements.newChat.click();
        } else if (event.key === "/" && !typing) {
            event.preventDefault();
            elements.historySearch.focus();
        } else if (event.key === "Escape") {
            elements.sidebar.classList.remove("sidebar-open");
        }
    });

    async function initialize() {
        await loadSettings();
        try {
            await refreshConversations();
            if (conversations.length) await openConversation(conversations[0].id);
        } catch (error) {
            showError(error.message);
        }
        updateSendButton();
    }

    initialize();
})();
