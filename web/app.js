
let me = null;
let mode = "global";
let roomId = 1;
let targetUser = null;
let lastId = 0;
let oldestId = null;
let pollTimer = null;
let heartbeatTimer = null;
let roomSyncTimer = null;
let selectedImage = null;
let mobileNavigationReady = false;
let replyingTo = null;
let allUsers = [];
let mentionState = {
    start: -1,
    query: "",
    items: [],
    index: 0
};
let seenMessageIds = new Set();
let suppressNextPollNotifications = true;
let notificationSettings = {
    enabled: true,
    privateMessages: true,
    mentions: true,
    replies: true,
    sound: false
};
let conversationSyncTimer = null;

const $ = id => document.getElementById(id);

async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    const isFormData = options.body instanceof FormData;

    if (options.body && !isFormData && !headers.has("Content-Type")) {
        headers.set("Content-Type", "application/json");
    }

    const response = await fetch("/api" + path, {
        credentials: "same-origin",
        ...options,
        headers
    });

    let data = {};

    try {
        data = await response.json();
    } catch {
        data = {};
    }

    if (!response.ok) {
        throw new Error(data.error || "Request failed");
    }

    return data;
}

function post(path, body = {}) {
    return api(path, {
        method: "POST",
        body: JSON.stringify(body)
    });
}

function put(path, body = {}) {
    return api(path, {
        method: "PUT",
        body: JSON.stringify(body)
    });
}

function remove(path) {
    return api(path, { method: "DELETE" });
}

function getUserObject(data) {
    return data.user || data;
}

/* DIALOG */

function showDialog(title, content) {
    $("dialog-title").textContent = title;
    $("dialog-content").replaceChildren();

    if (typeof content === "string") {
        $("dialog-content").textContent = content;
    } else {
        $("dialog-content").appendChild(content);
    }

    $("dialog").classList.remove("hidden");
}

function closeDialog() {
    $("dialog").classList.add("hidden");
}

$("dialog-close").onclick = closeDialog;

/* LOGIN AND REGISTRATION */

$("show-register").onclick = () => {
    $("login-form").classList.add("hidden");
    $("register-form").classList.remove("hidden");
};

$("show-login").onclick = () => {
    $("register-form").classList.add("hidden");
    $("login-form").classList.remove("hidden");
};

$("login-form").onsubmit = async event => {
    event.preventDefault();

    try {
        const data = await post("/login", {
            username: $("login-username").value.trim(),
            password: $("login-password").value
        });

        me = getUserObject(data);
        await startApplication();

    } catch (error) {
        $("login-error").textContent = error.message;
    }
};

$("register-form").onsubmit = async event => {
    event.preventDefault();

    try {
        const data = await post("/register", {
            username: $("register-username").value.trim(),
            password: $("register-password").value
        });

        me = getUserObject(data);
        await startApplication();

    } catch (error) {
        $("register-error").textContent = error.message;
    }
};

/* APPLICATION STARTUP */

async function startApplication() {
    $("login-page").classList.add("hidden");
    $("application").classList.remove("hidden");

    setupMobileNavigation();
    setupImageControls();
    setupReplyAndMentionControls();

    await loadMyProfile();
    updateHeaderProfile();
    applyTheme();

    if (me.role === "admin") {
        $("admin-button").classList.remove("hidden");
        $("admin-logs-button").classList.remove("hidden");
    } else {
        $("admin-button").classList.add("hidden");
        $("admin-logs-button").classList.add("hidden");
    }

    await loadUsers();
    await loadRooms();
    await openGlobal();
    await loadConversations();

    await heartbeat();
    await updateOnline();

    clearInterval(pollTimer);
    clearInterval(heartbeatTimer);
    clearInterval(roomSyncTimer);
    clearInterval(conversationSyncTimer);

    pollTimer = setInterval(pollMessages, 5000);
    heartbeatTimer = setInterval(heartbeat, 30000);
    roomSyncTimer = setInterval(syncRooms, 10000);
    conversationSyncTimer = setInterval(loadConversations, 10000);
}

async function restoreSession() {
    try {
        const data = await api("/me");
        me = getUserObject(data);

        if (!me || !me.id) {
            throw new Error("Invalid session");
        }

        await startApplication();

    } catch (error) {
        me = null;
        $("login-page").classList.remove("hidden");
        $("application").classList.add("hidden");
    }
}

/* PROFILE */

async function loadMyProfile() {
    const data = await api("/me");
    me = getUserObject(data);

    const settings = me.settings || {};

    notificationSettings.enabled =
        Boolean(settings.notification_enabled ?? true);

    notificationSettings.privateMessages =
        Boolean(settings.notify_private_messages ?? true);

    notificationSettings.mentions =
        Boolean(settings.notify_mentions ?? true);

    notificationSettings.replies =
        Boolean(settings.notify_replies ?? true);

    notificationSettings.sound =
        Boolean(settings.notification_sound ?? true);
}

function updateHeaderProfile() {
    if (!me) return;

    $("header-username").textContent =
        me.display_name || me.username;

    const avatar = $("current-user-avatar");

    if (avatar) {
        if (me.avatar) {
            avatar.src = me.avatar;
            avatar.classList.remove("hidden");
        } else {
            avatar.removeAttribute("src");
            avatar.classList.add("hidden");
        }
    }
}


async function openUserProfile(userId) {
    try {
        const user = await api("/users/" + userId);

        const content = document.createElement("div");
        content.className = "dialog-section";

        if (user.avatar) {
            const avatar = document.createElement("img");
            avatar.src = user.avatar;
            avatar.className = "profile-avatar";
            avatar.alt = "User avatar";

            content.appendChild(avatar);
        }

        const displayName = document.createElement("h2");
        displayName.textContent =
            user.display_name || user.username;

        const username = document.createElement("p");
        username.textContent = "@" + user.username;

        const about = document.createElement("p");
        about.textContent = user.about || "No description provided.";

        const joined = document.createElement("p");
        joined.textContent = "Joined: " + user.created_at;

        content.append(
            displayName,
            username,
            about,
            joined
        );

        if (user.id !== me.id) {
            const messageButton = document.createElement("button");
            messageButton.textContent = "Send Message";

            messageButton.onclick = async () => {
                closeDialog();
                await openPrivate(user);
            };

            content.appendChild(messageButton);
        }

        showDialog("User Profile", content);

    } catch (error) {
        alert(error.message);
    }
}


/* SETTINGS */

function setupSettings() {
    const settingsButton = $("settings-button");
    const settingsDialog = $("settings-dialog");
    const settingsClose = $("settings-close");
    const settingsForm = $("settings-form");

    if (!settingsButton || !settingsDialog || !settingsForm) {
        return;
    }

    settingsButton.onclick = openSettings;

    settingsClose.onclick = () => {
        settingsDialog.classList.add("hidden");
    };

    settingsDialog.addEventListener("click", event => {
        if (event.target === settingsDialog) {
            settingsDialog.classList.add("hidden");
        }
    });

    const avatarInput = $("settings-avatar");
    const avatarPreview = $("settings-avatar-preview");

    if (avatarInput) {
        avatarInput.onchange = () => {
            const file = avatarInput.files[0];

            if (!file) return;

            if (!file.type.startsWith("image/")) {
                alert("Please select an image.");
                avatarInput.value = "";
                return;
            }

            if (!["image/jpeg", "image/png", "image/webp"].includes(file.type)) {
                alert("Only JPEG, PNG and WebP images are supported.");
                avatarInput.value = "";
                return;
            }

            if (file.size > 10 * 1024 * 1024) {
                alert("Avatar must be smaller than 10 MB.");
                avatarInput.value = "";
                return;
            }

            const reader = new FileReader();

            reader.onload = event => {
                avatarPreview.src = event.target.result;
            };

            reader.readAsDataURL(file);
        };
    }

    settingsForm.onsubmit = saveSettings;
}

async function openSettings() {
    try {
        await loadMyProfile();

        $("settings-dialog").classList.remove("hidden");

        $("settings-display-name").value =
            me.display_name || "";

        $("settings-about").value =
            me.about || "";

        $("settings-user-id").value =
            me.id;

        $("settings-username").value =
            me.username;

        $("setting-notifications").checked =
            notificationSettings.enabled;

        $("setting-private-notifications").checked =
            notificationSettings.privateMessages;

        $("setting-mentions").checked =
            notificationSettings.mentions;

        $("setting-replies").checked =
            notificationSettings.replies;

        $("setting-notification-sound").checked =
            notificationSettings.sound;

        $("settings-theme").value =
            me.settings?.theme || "light";

        const preview = $("settings-avatar-preview");

        if (me.avatar) {
            preview.src = me.avatar;
        } else {
            preview.removeAttribute("src");
        }

        $("settings-error").textContent = "";

    } catch (error) {
        alert(error.message);
    }
}

async function saveSettings(event) {
    event.preventDefault();

    const errorBox = $("settings-error");
    errorBox.textContent = "";

    const avatarFile = $("settings-avatar").files[0];

    try {
        const settings = {
            display_name: $("settings-display-name").value.trim(),
            about: $("settings-about").value.trim(),

            settings: {
                notification_enabled:
                    $("setting-notifications").checked,

                notify_private_messages:
                    $("setting-private-notifications").checked,

                notify_mentions:
                    $("setting-mentions").checked,

                notify_replies:
                    $("setting-replies").checked,

                notification_sound:
            $("setting-notification-sound").checked,

                theme:
                    $("settings-theme").value
            }
        };

        await put("/profile", settings);

        if (avatarFile) {
            const formData = new FormData();
            formData.append("image", avatarFile);

            await api("/profile/avatar", {
                method: "POST",
                body: formData
            });
        }

        notificationSettings.enabled =
            settings.settings.notification_enabled;

        notificationSettings.privateMessages =
            settings.settings.notify_private_messages;

        notificationSettings.mentions =
            settings.settings.notify_mentions;

        notificationSettings.replies =
            settings.settings.notify_replies;

        notificationSettings.sound =
            settings.settings.notification_sound;

        localStorage.setItem(
            "litechat_notification_sound",
            String(notificationSettings.sound)
        );

        if (
            notificationSettings.enabled &&
            "Notification" in window &&
            Notification.permission === "default"
        ) {
            await Notification.requestPermission();
        }

        await loadMyProfile();

        updateHeaderProfile();
        applyTheme();

        $("settings-avatar").value = "";
        $("settings-dialog").classList.add("hidden");

    } catch (error) {
        errorBox.textContent = error.message;
    }
}

function applyTheme() {
    const theme = me?.settings?.theme === "dark"
        ? "dark"
        : "light";

    document.body.dataset.theme = theme;
}


/* USERS */

async function loadUsers() {
    const data = await api("/users");

    // Keep all users available for mentions and new conversations.
    allUsers = data.users || [];
}


async function loadConversations() {
    if (!me) return;

    try {
        const data = await api("/conversations");

        const list = $("user-list");
        list.replaceChildren();

        const conversations = data.conversations || [];

        if (!conversations.length) {
            const empty = document.createElement("p");
            empty.className = "empty-conversations";
            empty.textContent = "No conversations yet.";
            list.appendChild(empty);
            return;
        }

        conversations.forEach(user => {
            const button = document.createElement("button");
            button.type = "button";
            button.className = "nav-item conversation-item";

            const name = document.createElement("span");
            name.textContent =
                user.display_name || user.username;

            button.appendChild(name);

            if (user.unread_count > 0) {
                const badge = document.createElement("span");
                badge.className = "unread-badge";
                badge.textContent =
                    user.unread_count > 99
                        ? "99+"
                        : user.unread_count;

                button.appendChild(badge);
            }

            if (
                mode === "private" &&
                targetUser &&
                Number(targetUser.id) === Number(user.id)
            ) {
                button.classList.add("selected");
            }

            button.title = "@" + user.username;
            button.onclick = () => openPrivate(user);

            list.appendChild(button);
        });

    } catch (error) {
        console.error("Unable to refresh conversations:", error);
    }
}


async function openPrivate(user) {
    mode = "private";
    targetUser = user;
    roomId = null;

    resetMessages();

    $("chat-title").textContent =
        user.display_name || user.username;

    $("chat-description").textContent =
        "Private conversation with @" + user.username;

    selectNav(null);

    await pollMessages();
    await loadConversations();

    closeMobileSidebar();
}

async function openNewMessageDialog() {
    try {
        await loadUsers();

        const content = document.createElement("div");
        content.className = "dialog-section";

        const search = document.createElement("input");
        search.type = "search";
        search.placeholder = "Search usernames...";
        search.className = "new-message-search";

        const results = document.createElement("div");
        results.className = "new-message-results";

        function renderResults() {
            results.replaceChildren();

            const query = search.value.trim().toLowerCase();

            const matches = allUsers.filter(user => {
                const username = user.username.toLowerCase();
                const displayName =
                    (user.display_name || "").toLowerCase();

                return (
                    username.includes(query) ||
                    displayName.includes(query)
                );
            });

            if (!matches.length) {
                results.textContent = "No users found.";
                return;
            }

            matches.forEach(user => {
                const button = document.createElement("button");
                button.type = "button";
                button.className = "nav-item new-message-user";

                button.textContent =
                    (user.display_name || user.username) +
                    "  @" + user.username;

                button.onclick = async () => {
                    closeDialog();
                    await openPrivate(user);
                };

                results.appendChild(button);
            });
        }

        search.addEventListener("input", renderResults);

        content.append(search, results);

        renderResults();

        showDialog("New Message", content);
        search.focus();

    } catch (error) {
        alert(error.message);
    }
}


$("new-message-button").onclick = openNewMessageDialog;

/* ROOM LIST */

async function loadRooms() {
    const data = await api("/rooms");
    $("room-list").replaceChildren();

    data.rooms.forEach(room => {
        const button = document.createElement("button");

        button.className = "nav-item";
        button.textContent = room.name;
        button.title = room.name;
        button.dataset.roomId = room.id;

        button.onclick = () => openRoom(room);

        $("room-list").appendChild(button);
    });
}

async function syncRooms() {
    if (!me) return;

    try {
        const data = await api("/rooms");

        const currentRoom = mode === "global" ? roomId : null;

        const stillMember = currentRoom === null ||
            currentRoom === 1 ||
            data.rooms.some(room => room.id === currentRoom);

        await loadRooms();

        if (!stillMember) {
            await openGlobal();
            return;
        }

        if (mode === "global" && roomId !== 1) {
            const updatedRoom = data.rooms.find(
                room => room.id === roomId
            );

            if (updatedRoom) {
                $("chat-title").textContent = updatedRoom.name;
                $("chat-description").textContent =
                    updatedRoom.description || "Chatroom";
            }
        }

    } catch (error) {
        // Keep the current chat open if the sidebar refresh fails.
    }
}

function selectNav(button) {
    document.querySelectorAll(".nav-item").forEach(item => {
        item.classList.remove("selected");
    });

    if (button) button.classList.add("selected");
}

function resetMessages() {
    lastId = 0;
    oldestId = null;
    seenMessageIds.clear();

    suppressNextPollNotifications = true;

    $("messages").replaceChildren();
    $("older-button").classList.add("hidden");
    $("room-actions").replaceChildren();

    clearImageSelection();
    clearReply();
    hideMentionSuggestions();
}

async function openGlobal() {
    mode = "global";
    targetUser = null;
    roomId = 1;

    resetMessages();

    $("chat-title").textContent = "Global Chat";
    $("chat-description").textContent =
        "Messages visible to everyone";

    selectNav($("global-button"));

    await pollMessages();
    closeMobileSidebar();
}

$("global-button").onclick = openGlobal;

async function openRoom(room) {
    mode = "global";
    targetUser = null;
    roomId = room.id;

    resetMessages();

    $("chat-title").textContent = room.name;
    $("chat-description").textContent =
        room.description || "Chatroom";

    const button = [...$("room-list").children]
        .find(item => Number(item.dataset.roomId) === Number(room.id));

    selectNav(button);

    await loadRoomActions();
    await pollMessages();

    closeMobileSidebar();
}

/* ROOM ACTIONS */

async function loadRoomActions() {
    $("room-actions").replaceChildren();

    if (roomId === 1) return;

    const selectedRoomId = roomId;
    const info = await api("/rooms/" + selectedRoomId);

    if (roomId !== selectedRoomId) return;

    const button = document.createElement("button");
    button.textContent = "Room info";
    button.onclick = () => showRoomInfo(info);

    $("room-actions").appendChild(button);

    if (info.my_role === "owner" || me.role === "admin") {
        const manage = document.createElement("button");
        manage.textContent = "Manage";
        manage.onclick = manageRoom;

        $("room-actions").appendChild(manage);

    } else if (info.my_role === "moderator") {
        const manage = document.createElement("button");
        manage.textContent = "Moderate";
        manage.onclick = manageMembers;

        $("room-actions").appendChild(manage);
    }
}

function showRoomInfo(room) {
    const content = document.createElement("div");

    content.innerHTML = `
        <div class="dialog-section">
            <h3>Chatroom information</h3>
            <div class="data-row"><span>Name</span><b id="info-name"></b></div>
            <div class="data-row"><span>Chat ID</span><b id="info-code"></b></div>
            <div class="data-row"><span>Visibility</span><b id="info-visibility"></b></div>
            <div class="data-row"><span>Members</span><b id="info-count"></b></div>
            <div class="data-row"><span>Owner</span><b id="info-owner"></b></div>
            <p id="info-description"></p>
            <button id="leave-room">Leave room</button>
        </div>
    `;

    content.querySelector("#info-name").textContent = room.name;
    content.querySelector("#info-code").textContent = room.room_code;
    content.querySelector("#info-visibility").textContent = room.visibility;
    content.querySelector("#info-count").textContent = room.member_count;

    content.querySelector("#info-owner").textContent =
        room.owner ? room.owner.username : "None";

    content.querySelector("#info-description").textContent =
        room.description || "No description";

    content.querySelector("#leave-room").onclick = async () => {
        if (!confirm("Leave this chatroom?")) return;

        try {
            await post("/rooms/" + room.id + "/leave");

            closeDialog();
            await loadRooms();
            await openGlobal();

        } catch (error) {
            alert(error.message);
        }
    };

    showDialog("Room Information", content);
}

/* CREATE ROOM */

$("create-room-button").onclick = () => {
    const form = document.createElement("div");

    form.innerHTML = `
        <div class="dialog-section">
            <label>Room name</label>
            <input id="new-room-name" maxlength="40">

            <label>Description</label>
            <textarea id="new-room-description" maxlength="200"></textarea>

            <label>Visibility</label>
            <select id="new-room-visibility">
                <option value="public">Public</option>
                <option value="private">Private</option>
            </select>

            <button id="create-room-submit">Create room</button>
        </div>
    `;

    form.querySelector("#create-room-submit").onclick = async () => {
        try {
            const data = await post("/rooms", {
                name: form.querySelector("#new-room-name").value,
                description: form.querySelector("#new-room-description").value,
                visibility: form.querySelector("#new-room-visibility").value
            });

            if (data.access_key) {
                alert(
                    "Private room created!\n\n" +
                    "Chat ID: " + data.room_code +
                    "\nAccess key: " + data.access_key +
                    "\n\nSave this key. It will not be displayed again."
                );
            }

            closeDialog();
            await loadRooms();

            const rooms = await api("/rooms");
            const created = rooms.rooms.find(
                room => room.id === data.room_id
            );

            if (created) await openRoom(created);

        } catch (error) {
            alert(error.message);
        }
    };

    showDialog("Create Chatroom", form);
};

/* PUBLIC ROOM DIRECTORY */

$("browse-rooms-button").onclick = async () => {
    try {
        const data = await api("/rooms/public");
        const content = document.createElement("div");

        if (!data.rooms.length) {
            content.textContent = "No public chatrooms available.";
        }

        data.rooms.forEach(room => {
            const section = document.createElement("div");
            section.className = "dialog-section";

            const title = document.createElement("h3");
            title.textContent = room.name;

            const description = document.createElement("p");
            description.textContent =
                room.description || "No description";

            const members = document.createElement("p");
            members.textContent = room.member_count + " members";

            const join = document.createElement("button");
            join.textContent = "Join";

            join.onclick = async () => {
                try {
                    await post("/rooms/" + room.id + "/join");

                    closeDialog();
                    await loadRooms();

                    const rooms = await api("/rooms");
                    const joined = rooms.rooms.find(
                        item => item.id === room.id
                    );

                    if (joined) await openRoom(joined);

                } catch (error) {
                    alert(error.message);
                }
            };

            section.append(title, description, members, join);
            content.appendChild(section);
        });

        showDialog("Public Chatrooms", content);

    } catch (error) {
        alert(error.message);
    }
};

/* JOIN PRIVATE ROOM */

$("join-private-button").onclick = () => {
    const form = document.createElement("div");

    form.innerHTML = `
        <div class="dialog-section">
            <label>Chat ID</label>
            <input id="private-code" placeholder="XXXXXX">

            <label>Access key</label>
            <input id="private-key" placeholder="XXXXXX">

            <button id="private-join-submit">Join private room</button>
        </div>
    `;

    form.querySelector("#private-join-submit").onclick = async () => {
        try {
            const data = await post("/rooms/join-private", {
                room_code: form.querySelector("#private-code").value,
                access_key: form.querySelector("#private-key").value
            });

            closeDialog();
            await loadRooms();

            const rooms = await api("/rooms");
            const room = rooms.rooms.find(
                item => item.id === data.room_id
            );

            if (room) await openRoom(room);

        } catch (error) {
            alert(error.message);
        }
    };

    showDialog("Join Private Room", form);
};

/* MANAGE ROOM */

async function manageRoom() {
    const selectedRoomId = roomId;
    const room = await api("/rooms/" + selectedRoomId);

    if (roomId !== selectedRoomId) return;

    const content = document.createElement("div");

    content.innerHTML = `
        <div class="dialog-section">
            <h3>Room settings</h3>

            <label>Room name</label>
            <input id="edit-room-name">

            <label>Description</label>
            <textarea id="edit-room-description"></textarea>

            <label>Avatar URL</label>
            <input id="edit-room-avatar">

            <label>Visibility</label>
            <select id="edit-room-visibility">
                <option value="public">Public</option>
                <option value="private">Private</option>
            </select>

            <button id="save-room">Save changes</button>
            <button id="delete-room">Delete room</button>
        </div>

        <div class="dialog-section">
            <h3>Members and moderators</h3>
            <button id="manage-members">Manage members</button>
        </div>

        <div class="dialog-section">
            <h3>Private room access</h3>
            <button id="regenerate-key">Regenerate access key</button>
        </div>
    `;

    content.querySelector("#edit-room-name").value = room.name;
    content.querySelector("#edit-room-description").value =
        room.description || "";

    content.querySelector("#edit-room-avatar").value =
        room.avatar || "";

    content.querySelector("#edit-room-visibility").value =
        room.visibility;

    content.querySelector("#save-room").onclick = async () => {
        try {
            const newName =
                content.querySelector("#edit-room-name").value;

            await put("/rooms/" + selectedRoomId, {
                name: newName,
                description:
                    content.querySelector("#edit-room-description").value,

                avatar:
                    content.querySelector("#edit-room-avatar").value,

                visibility:
                    content.querySelector("#edit-room-visibility").value
            });

            closeDialog();
            await loadRooms();

            await openRoom({
                id: selectedRoomId,
                name: newName
            });

        } catch (error) {
            alert(error.message);
        }
    };

    content.querySelector("#delete-room").onclick = async () => {
        if (!confirm("Permanently delete this chatroom and its messages?")) {
            return;
        }

        try {
            await remove("/rooms/" + selectedRoomId);

            closeDialog();
            await loadRooms();
            await openGlobal();

        } catch (error) {
            alert(error.message);
        }
    };

    content.querySelector("#manage-members").onclick = manageMembers;

    content.querySelector("#regenerate-key").onclick = async () => {
        if (room.visibility !== "private") {
            alert("This room is public.");
            return;
        }

        if (!confirm("Generate a new key? The old key will stop working.")) {
            return;
        }

        try {
            const data = await post(
                "/rooms/" + selectedRoomId + "/regenerate-key"
            );

            alert("New access key:\n" + data.access_key);

        } catch (error) {
            alert(error.message);
        }
    };

    showDialog("Manage Chatroom", content);
}

/* MEMBER MANAGEMENT */

async function manageMembers() {
    try {
        const selectedRoomId = roomId;
        const data = await api("/rooms/" + selectedRoomId + "/members");

        if (roomId !== selectedRoomId) return;

        const content = document.createElement("div");

        if (!data.members.length) {
            content.textContent = "No members found.";
        }

        data.members.forEach(member => {
            const section = document.createElement("div");
            section.className = "dialog-section";

            const title = document.createElement("h3");
            title.textContent =
                (member.display_name || member.username) +
                " (" + member.role + ")";

            section.appendChild(title);

            if (member.id !== me.id && member.role !== "owner") {
                const promote = document.createElement("button");

                promote.textContent =
                    member.role === "moderator"
                        ? "Remove moderator"
                        : "Make moderator";

                promote.onclick = async () => {
                    try {
                        await put(
                            "/rooms/" + selectedRoomId +
                            "/members/" + member.id,
                            {
                                role: member.role === "moderator"
                                    ? "member"
                                    : "moderator"
                            }
                        );

                        await manageMembers();

                    } catch (error) {
                        alert(error.message);
                    }
                };

                const kick = document.createElement("button");
                kick.textContent = "Kick";

                kick.onclick = async () => {
                    if (!confirm("Remove this member from the room?")) return;

                    try {
                        await remove(
                            "/rooms/" + selectedRoomId +
                            "/members/" + member.id
                        );

                        await manageMembers();

                    } catch (error) {
                        alert(error.message);
                    }
                };

                const ban = document.createElement("button");
                ban.textContent = "Ban";

                ban.onclick = async () => {
                    const reason = prompt("Reason for room ban:") || "";

                    try {
                        await post(
                            "/rooms/" + selectedRoomId +
                            "/ban/" + member.id,
                            { reason }
                        );

                        await manageMembers();

                    } catch (error) {
                        alert(error.message);
                    }
                };

                section.append(promote, kick, ban);
            }

            content.appendChild(section);
        });

        showDialog("Room Members", content);

    } catch (error) {
        alert(error.message);
    }
}

/* IMAGE UPLOAD CONTROLS */

function setupImageControls() {
    const form = $("send-form");

    if (!form || $("image-file-input")) return;

    const fileInput = document.createElement("input");
    fileInput.type = "file";
    fileInput.id = "image-file-input";
    fileInput.accept = "image/jpeg,image/png,image/webp";
    fileInput.hidden = true;

    const attachButton = document.createElement("button");
    attachButton.type = "button";
    attachButton.id = "attach-image-button";
    attachButton.className = "image-upload-button";
    attachButton.textContent = "Attach image";

    const preview = document.createElement("div");
    preview.id = "image-preview";
    preview.className = "image-preview hidden";

    preview.innerHTML = `
        <img id="image-preview-picture" alt="Image preview">
        <span id="image-preview-name"></span>
        <button type="button" id="remove-image-button">Remove</button>
    `;

    form.parentElement.insertBefore(preview, form);
    form.appendChild(fileInput);

    const messageInput = $("message-input");
    form.insertBefore(attachButton, messageInput);

    attachButton.onclick = () => fileInput.click();

    fileInput.onchange = () => {
        const file = fileInput.files[0];

        if (!file) {
            clearImageSelection();
            return;
        }

        if (!file.type.startsWith("image/")) {
            alert("Please select an image.");
            clearImageSelection();
            return;
        }

        if (!["image/jpeg", "image/png", "image/webp"].includes(file.type)) {
            alert("Only JPEG, PNG and WebP images are supported.");
            clearImageSelection();
            return;
        }

        if (file.size > 10 * 1024 * 1024) {
            alert("Image must be smaller than 10 MB.");
            clearImageSelection();
            return;
        }

        selectedImage = file;

        const reader = new FileReader();

        reader.onload = event => {
            $("image-preview-picture").src = event.target.result;
        };

        reader.readAsDataURL(file);

        $("image-preview-name").textContent = file.name;
        $("image-preview").classList.remove("hidden");
    };

    $("remove-image-button").onclick = clearImageSelection;
}

function clearImageSelection() {
    selectedImage = null;

    const input = $("image-file-input");

    if (input) input.value = "";

    if ($("image-preview")) {
        $("image-preview").classList.add("hidden");
    }

    if ($("image-preview-picture")) {
        $("image-preview-picture").removeAttribute("src");
    }
}

async function uploadSelectedImage(caption) {
    const formData = new FormData();

    formData.append("image", selectedImage);

    if (caption) {
        formData.append("message", caption);
    }

    if (replyingTo) {
        formData.append("reply_to_id", replyingTo.id);
    }

    let path;

    if (mode === "global") {
        formData.append("room_id", roomId);
        path = "/messages/global/image";
    } else {
        path = "/messages/private/" + targetUser.id + "/image";
    }

    await api(path, {
        method: "POST",
        body: formData
    });

    clearImageSelection();
    clearReply();

    $("message-input").value = "";

    await pollMessages();
}

/* NOTIFICATIONS */

function playNotificationSound() {
    if (!notificationSettings.sound) return;

    try {
        const AudioContext =
            window.AudioContext || window.webkitAudioContext;

        if (!AudioContext) return;

        const context = new AudioContext();
        const oscillator = context.createOscillator();
        const gain = context.createGain();

        oscillator.type = "sine";
        oscillator.frequency.value = 660;

        gain.gain.setValueAtTime(0.12, context.currentTime);
        gain.gain.exponentialRampToValueAtTime(
            0.001,
            context.currentTime + 0.2
        );

        oscillator.connect(gain);
        gain.connect(context.destination);

        oscillator.start();
        oscillator.stop(context.currentTime + 0.2);

        oscillator.onended = () => context.close();

    } catch (error) {
        // Sound may be blocked until the user interacts with the page.
    }
}

function isMention(message) {
    const text = message.message || "";
    const username = me.username || "";

    if (!username) return false;

    const escaped = username.replace(
        /[.*+?^${}()|[\]\\]/g,
        "\\$&"
    );

    const pattern = new RegExp(
        "(^|[^a-zA-Z0-9_])@" + escaped + "(?=$|[^a-zA-Z0-9_])",
        "i"
    );

    return pattern.test(text);
}

function shouldNotify(message) {
    if (!notificationSettings.enabled) return false;
    if (message.sender_id === me.id) return false;

    if (mode === "private") {
        return notificationSettings.privateMessages;
    }

    if (
        notificationSettings.mentions &&
        isMention(message)
    ) {
        return true;
    }

    if (
        notificationSettings.replies &&
        message.reply_to &&
        message.reply_to.sender_id === me.id
    ) {
        return true;
    }

    return false;
}

function notifyMessage(message) {
    if (!shouldNotify(message)) return;

    const sender = mode === "private"
        ? (message.sender_username || message.sender_name || "User")
        : (
            message.sender_display_name ||
            message.sender_username ||
            message.sender_name ||
            "User"
        );

    const body = message.message || "Sent an image.";

    if (
        "Notification" in window &&
        Notification.permission === "granted" &&
        document.hidden
    ) {
        try {
            new Notification(sender, {
                body: body.slice(0, 150),
                icon: message.sender_avatar || undefined,
                tag: "litechat-" + message.id
            });
        } catch (error) {}
    }

    playNotificationSound();
}

/* MESSAGE DISPLAY AND HISTORY */

function appendMessages(messages, older = false, silent = false) {
    const box = $("messages");
    const previousHeight = box.scrollHeight;
    const previousTop = box.scrollTop;

    messages.forEach(message => {
        if (seenMessageIds.has(message.id)) return;

        seenMessageIds.add(message.id);

        if (!older && !silent) {
            notifyMessage(message);
        }

        const item = document.createElement("div");
        item.className = "message";

        if (message.sender_id === me.id) {
            item.classList.add("mine");
        }

        const header = document.createElement("div");
        header.className = "message-header";

        if (message.sender_avatar) {
            const avatar = document.createElement("img");

            avatar.className = "message-avatar profile-clickable";
            avatar.src = message.sender_avatar;
            avatar.alt = "";
            avatar.loading = "lazy";

            avatar.onclick = () => {
                openUserProfile(message.sender_id);
            };

            header.appendChild(avatar);
        }

        const author = document.createElement("span");
        author.className = "message-author";

        author.classList.add("profile-clickable");


        if (mode === "private") {
            author.textContent =
                message.sender_username ||
                message.sender_name ||
                "User";
        } else {
            author.textContent =
                message.sender_display_name ||
                message.sender_username ||
                message.sender_name ||
                "User";
        }

        const time = document.createElement("span");
        time.className = "message-time";
        time.textContent = message.created_at || "";

        header.append(author, time);

        const body = document.createElement("div");
        body.className = "message-body";
        body.textContent = message.message || "";

        // Show the original message when this message is a reply.
        if (message.reply_to) {
            const replyPreview = document.createElement("div");

            replyPreview.className = "reply-preview";

            const replyName =
                message.reply_to.sender_display_name ||
                message.reply_to.sender_username ||
                "User";

            replyPreview.textContent =
                "Replying to " + replyName + ": " +
                (message.reply_to.message || "").slice(0, 100);

            item.appendChild(replyPreview);
        }

        item.append(header, body);

        // Message actions.
        const actions = document.createElement("div");
        actions.className = "message-actions";

        // Reply button.
        const replyButton = document.createElement("button");

        replyButton.type = "button";
        replyButton.className = "reply-button";
        replyButton.textContent = "Reply";

        replyButton.onclick = () => setReplyTarget(message);

        actions.appendChild(replyButton);

        // Delete button: own messages or website administrators.
        if (
            message.sender_id === me.id ||
            me.role === "admin"
        ) {
            const deleteButton = document.createElement("button");

            deleteButton.type = "button";
            deleteButton.className = "delete-message-button";
            deleteButton.textContent = "Delete";

            deleteButton.onclick = async () => {
                if (!confirm("Delete this message permanently?")) {
                    return;
                }

                try {
                    await remove("/messages/" + message.id);

                    item.remove();
                    seenMessageIds.delete(message.id);

                    await loadConversations();

                } catch (error) {
                    alert(error.message);
                }
            };

            actions.appendChild(deleteButton);
        }

        item.appendChild(actions);

        if (message.attachments && message.attachments.length) {
            const attachments = document.createElement("div");
            attachments.className = "message-attachments";

            message.attachments.forEach(attachment => {
                const image = document.createElement("img");

                image.className = "message-image";
                image.loading = "lazy";

                image.alt = attachment.original_filename || "Shared image";

                image.src =
                    "/api/attachments/" + attachment.id + "?thumbnail=1";

                image.onclick = () => {
                    window.open(
                        "/api/attachments/" + attachment.id,
                        "_blank",
                        "noopener"
                    );
                };

                attachments.appendChild(image);
            });

            item.appendChild(attachments);
        }

        if (older) {
            box.prepend(item);
        } else {
            box.append(item);
        }

        lastId = Math.max(lastId, message.id);

        if (oldestId === null || message.id < oldestId) {
            oldestId = message.id;
        }
    });

    if (older) {
        box.scrollTop =
            previousTop + (box.scrollHeight - previousHeight);
    } else if (messages.length) {
        box.scrollTop = box.scrollHeight;
    }

    $("older-button").classList.toggle(
        "hidden",
        messages.length === 0
    );
}

async function pollMessages() {
    if (!me) return;

    const requestedMode = mode;
    const requestedRoomId = roomId;
    const requestedUserId = targetUser ? targetUser.id : null;
    const requestedLastId = lastId;

    try {
        let path;

        if (requestedMode === "global") {
            path =
                `/messages/global?room_id=${requestedRoomId}` +
                `&after=${requestedLastId}&limit=50`;
        } else {
            if (!requestedUserId) return;

            path =
                `/messages/private/${requestedUserId}` +
                `?after=${requestedLastId}&limit=50`;
        }

        const data = await api(path);

        // Do not display results from a previous chat after switching.
        if (
            mode !== requestedMode ||
            roomId !== requestedRoomId ||
            (targetUser ? targetUser.id : null) !== requestedUserId
        ) {
            return;
        }

        const silent = suppressNextPollNotifications;

        appendMessages(data.messages, false, silent);

        suppressNextPollNotifications = false;

        if (requestedMode === "private" && requestedUserId) {
            try {
                await post(
                    "/conversations/" + requestedUserId + "/read"
                );

                await loadConversations();
            } catch (error) {
                console.error("Unable to mark conversation as read:", error);
            }
        }

        $("connection-status").textContent =
            "Connected. Messages are saved on the server.";

        await updateOnline();

    } catch (error) {
        $("connection-status").textContent =
            "Connection problem. Retrying...";
    }
}

$("older-button").onclick = async () => {
    if (!oldestId) return;

    try {
        let path;

        if (mode === "global") {
            path =
                `/messages/global?room_id=${roomId}` +
                `&before=${oldestId}&limit=50`;
        } else {
            path =
                `/messages/private/${targetUser.id}` +
                `?before=${oldestId}&limit=50`;
        }

        const data = await api(path);

        if (!data.messages.length) {
            $("older-button").classList.add("hidden");
            return;
        }

        appendMessages(data.messages, true);

    } catch (error) {
        alert(error.message);
    }
};


/* REPLIES AND MENTIONS */

function setupReplyAndMentionControls() {
    const form = $("send-form");
    const input = $("message-input");

    if (!form || !input) return;

    if (!$("reply-banner")) {
        const banner = document.createElement("div");

        banner.id = "reply-banner";
        banner.className = "reply-banner hidden";

        const text = document.createElement("span");
        text.id = "reply-banner-text";

        const cancel = document.createElement("button");
        cancel.type = "button";
        cancel.textContent = "Cancel";
        cancel.onclick = clearReply;

        banner.append(text, cancel);

        form.parentElement.insertBefore(banner, form);
    }

    if (!$("mention-suggestions")) {
        const suggestions = document.createElement("div");

        suggestions.id = "mention-suggestions";
        suggestions.className = "mention-suggestions hidden";

        form.parentElement.insertBefore(suggestions, form);
    }

    input.addEventListener("input", renderMentionSuggestions);

    input.addEventListener("keydown", event => {
        const suggestions = $("mention-suggestions");

        if (!suggestions || suggestions.classList.contains("hidden")) {
            return;
        }

        if (event.key === "ArrowDown") {
            event.preventDefault();

            mentionState.index =
                (mentionState.index + 1) % mentionState.items.length;

            renderMentionSuggestionSelection();
        }

        if (event.key === "ArrowUp") {
            event.preventDefault();

            mentionState.index =
                (mentionState.index - 1 + mentionState.items.length) %
                mentionState.items.length;

            renderMentionSuggestionSelection();
        }

        if (event.key === "Enter" || event.key === "Tab") {
            event.preventDefault();

            const user = mentionState.items[mentionState.index];

            if (user) insertMention(user);
        }

        if (event.key === "Escape") {
            hideMentionSuggestions();
        }
    });
}

function setReplyTarget(message) {
    replyingTo = {
        id: message.id,
        sender_id: message.sender_id,
        username: message.sender_username || message.sender_name || "User",
        display_name: message.sender_display_name || message.sender_username || "User",
        message: message.message || "Image attachment"
    };

    const name = replyingTo.display_name;

    $("reply-banner-text").textContent =
        "Replying to " + name + ": " +
        replyingTo.message.slice(0, 100);

    $("reply-banner").classList.remove("hidden");

    $("message-input").focus();
}

function clearReply() {
    replyingTo = null;

    if ($("reply-banner")) {
        $("reply-banner").classList.add("hidden");
    }
}

function hideMentionSuggestions() {
    const suggestions = $("mention-suggestions");

    if (suggestions) {
        suggestions.classList.add("hidden");
        suggestions.replaceChildren();
    }

    mentionState.items = [];
    mentionState.index = 0;
}

function renderMentionSuggestions() {
    const input = $("message-input");
    const cursor = input.selectionStart;

    const beforeCursor = input.value.slice(0, cursor);

    const match = beforeCursor.match(/(^|\s)@([a-zA-Z0-9_]*)$/);

    if (!match) {
        hideMentionSuggestions();
        return;
    }

    const query = match[2].toLowerCase();

    const start = cursor - query.length - 1;

    const users = [
        ...allUsers,
        {
            id: me.id,
            username: me.username,
            display_name: me.display_name
        }
    ];

    const matches = users
        .filter(user =>
            user.username.toLowerCase().startsWith(query)
        )
        .slice(0, 8);

    if (!matches.length) {
        hideMentionSuggestions();
        return;
    }

    mentionState.start = start;
    mentionState.query = query;
    mentionState.items = matches;
    mentionState.index = 0;

    const suggestions = $("mention-suggestions");
    suggestions.replaceChildren();

    matches.forEach((user, index) => {
        const button = document.createElement("button");

        button.type = "button";
        button.className = "mention-option";

        button.textContent =
            (user.display_name || user.username) +
            "  @" + user.username;

        button.onmousedown = event => {
            event.preventDefault();
        };

        button.onclick = () => insertMention(user);

        if (index === 0) {
            button.classList.add("selected");
        }

        suggestions.appendChild(button);
    });

    suggestions.classList.remove("hidden");
}

function renderMentionSuggestionSelection() {
    const suggestions = $("mention-suggestions");

    [...suggestions.children].forEach((button, index) => {
        button.classList.toggle(
            "selected",
            index === mentionState.index
        );
    });
}

function insertMention(user) {
    const input = $("message-input");

    const cursor = input.selectionStart;

    const before = input.value.slice(0, mentionState.start);
    const after = input.value.slice(cursor);

    const inserted = "@" + user.username + " ";

    input.value = before + inserted + after;

    const newCursor = before.length + inserted.length;

    input.focus();
    input.setSelectionRange(newCursor, newCursor);

    hideMentionSuggestions();
}

/* SEND MESSAGE */

$("send-form").onsubmit = async event => {
    event.preventDefault();

    const message = $("message-input").value.trim();

    if (!message && !selectedImage) return;

    try {
        if (selectedImage) {
            await uploadSelectedImage(message);

        } else if (mode === "global") {
            const body = {
                room_id: roomId,
                message
            };

            if (replyingTo) {
                body.reply_to_id = replyingTo.id;
            }

            await post("/messages/global", body);

            $("message-input").value = "";
            clearReply();
            hideMentionSuggestions();

            await pollMessages();

        } else {
            const body = {
                message
            };

            if (replyingTo) {
                body.reply_to_id = replyingTo.id;
            }

            await post("/messages/private/" + targetUser.id, body);

            $("message-input").value = "";
            clearReply();
            hideMentionSuggestions();

            await pollMessages();
        }

        $("message-input").focus();

    } catch (error) {
        alert(error.message);
    }
};

/* ONLINE STATUS */

async function heartbeat() {
    try {
        await post("/heartbeat");
    } catch (error) {}
}

async function updateOnline() {
    try {
        const data = await api("/status");
        $("online-count").textContent = data.online;
    } catch (error) {}
}

/* WEBSITE ADMINISTRATION */

async function openAdministration() {
    try {
        const [users, rooms] = await Promise.all([
            api("/admin/users"),
            api("/admin/rooms")
        ]);

        const content = document.createElement("div");
        content.className = "admin-panel";

        const tabs = document.createElement("div");
        tabs.className = "admin-tabs";

        const userTab = document.createElement("button");
        userTab.textContent = "Users";
        userTab.type = "button";

        const roomTab = document.createElement("button");
        roomTab.textContent = "Chatrooms";
        roomTab.type = "button";

        tabs.append(userTab, roomTab);

        const userPanel = document.createElement("div");
        userPanel.className = "admin-panel-content";

        const roomPanel = document.createElement("div");
        roomPanel.className = "admin-panel-content hidden";

        // -------------------------
        // USERS
        // -------------------------

        const userTitle = document.createElement("h3");
        userTitle.textContent =
            "Registered users (" + users.users.length + ")";

        const userList = document.createElement("div");
        userList.className = "admin-user-list";

        users.users.forEach(user => {
            const row = document.createElement("div");
            row.className = "admin-user-row";

            const information = document.createElement("div");
            information.className = "admin-user-information";

            const name = document.createElement("strong");
            name.textContent =
                (user.display_name || user.username) +
                " (@" + user.username + ")";

            const details = document.createElement("small");
            details.textContent =
                "ID: " + user.id +
                " · " + user.role +
                (user.banned_until
                    ? " · Suspended"
                    : "");

            information.append(name, details);

            const actions = document.createElement("div");
            actions.className = "admin-user-actions";

            // Ban / unban.
            const banButton = document.createElement("button");

            banButton.textContent = user.banned_until
                ? "Unban"
                : "Suspend";

            banButton.onclick = async () => {
                try {
                    if (user.banned_until) {
                        await remove(
                            "/admin/users/" + user.id + "/ban"
                        );
                    } else {
                        const daysText = prompt(
                            "Suspension duration in days. Enter 0 for permanent suspension:",
                            "7"
                        );

                        if (daysText === null) return;

                        const days = Number(daysText);

                        if (
                            !Number.isInteger(days) ||
                            days < 0 ||
                            days > 3650
                        ) {
                            alert("Enter a whole number between 0 and 3650.");
                            return;
                        }

                        const reason =
                            prompt("Reason for suspension:") || "";

                        await post(
                            "/admin/users/" + user.id + "/ban",
                            { days, reason }
                        );
                    }

                    closeDialog();
                    await openAdministration();

                } catch (error) {
                    alert(error.message);
                }
            };

            actions.appendChild(banButton);

            // Promote / demote.
            const roleButton = document.createElement("button");

            roleButton.textContent = user.role === "admin"
                ? "Remove admin"
                : "Make admin";

            roleButton.disabled = user.id === me.id;

            roleButton.onclick = async () => {
                const newRole =
                    user.role === "admin" ? "user" : "admin";

                if (!confirm(
                    "Change " + user.username + " to " + newRole + "?"
                )) return;

                try {
                    await put(
                        "/admin/users/" + user.id + "/role",
                        { role: newRole }
                    );

                    closeDialog();
                    await openAdministration();

                } catch (error) {
                    alert(error.message);
                }
            };

            actions.appendChild(roleButton);

            // Delete account.
            const deleteButton = document.createElement("button");

            deleteButton.textContent = "Delete account";
            deleteButton.disabled = user.id === me.id;

            deleteButton.onclick = async () => {
                if (!confirm(
                    "Permanently delete " + user.username + "?"
                )) return;

                try {
                    await remove("/admin/users/" + user.id);

                    closeDialog();
                    await openAdministration();

                } catch (error) {
                    alert(error.message);
                }
            };

            actions.appendChild(deleteButton);

            row.append(information, actions);
            userList.appendChild(row);
        });

        userPanel.append(userTitle, userList);

        // -------------------------
        // CHATROOMS
        // -------------------------

        const roomTitle = document.createElement("h3");
        roomTitle.textContent =
            "All chatrooms (" + rooms.rooms.length + ")";

        const roomList = document.createElement("div");
        roomList.className = "admin-room-list";

        rooms.rooms.forEach(room => {
            const row = document.createElement("div");
            row.className = "admin-room-row";

            const information = document.createElement("div");

            const name = document.createElement("strong");
            name.textContent = room.name;

            const details = document.createElement("small");
            details.textContent =
                room.visibility +
                " · " + room.member_count + " members" +
                " · Owner: " + (room.owner_name || "None");

            information.append(name, details);

            const actions = document.createElement("div");
            actions.className = "admin-user-actions";

            // Administrator can join private rooms without a key.
            if (room.visibility === "private") {
                const joinButton = document.createElement("button");
                joinButton.textContent = "Join private room";

                joinButton.onclick = async () => {
                    try {
                        await post(
                            "/admin/rooms/" + room.id + "/join"
                        );

                        await loadRooms();

                        const myRooms = await api("/rooms");

                        const joinedRoom = myRooms.rooms.find(
                            item => Number(item.id) === Number(room.id)
                        );

                        if (joinedRoom) {
                            closeDialog();
                            await openRoom(joinedRoom);
                        }

                    } catch (error) {
                        alert(error.message);
                    }
                };

                actions.appendChild(joinButton);
            }

            if (room.id !== 1) {
                const deleteButton = document.createElement("button");
                deleteButton.textContent = "Delete room";

                deleteButton.onclick = async () => {
                    if (!confirm(
                        "Permanently delete " + room.name +
                        " and its messages?"
                    )) return;

                    try {
                        await remove("/admin/rooms/" + room.id);

                        closeDialog();
                        await loadRooms();
                        await openGlobal();

                    } catch (error) {
                        alert(error.message);
                    }
                };

                actions.appendChild(deleteButton);
            }

            row.append(information, actions);
            roomList.appendChild(row);
        });

        roomPanel.append(roomTitle, roomList);

        // -------------------------
        // TAB SWITCHING
        // -------------------------

        function showTab(selected) {
            const showingUsers = selected === "users";

            userPanel.classList.toggle("hidden", !showingUsers);
            roomPanel.classList.toggle("hidden", showingUsers);

            userTab.classList.toggle("selected", showingUsers);
            roomTab.classList.toggle("selected", !showingUsers);
        }

        userTab.onclick = () => showTab("users");
        roomTab.onclick = () => showTab("rooms");

        content.append(tabs, userPanel, roomPanel);

        showTab("users");

        showDialog("Website Administration", content);

    } catch (error) {
        alert(error.message);
    }
}


$("admin-button").onclick = openAdministration;


/* SEPARATE ADMIN LOGS WINDOW */

$("admin-logs-button").onclick = async () => {
    try {
        const data = await api("/admin/logs");

        const content = document.createElement("div");
        content.className = "admin-logs-list";

        if (!data.logs.length) {
            content.textContent = "No administration logs available.";
        }

        data.logs.forEach(log => {
            const row = document.createElement("div");
            row.className = "admin-log-row";

            const action = document.createElement("strong");
            action.textContent = log.action;

            const details = document.createElement("p");
            details.textContent = log.details || "";

            const metadata = document.createElement("small");
            metadata.textContent =
                log.created_at +
                " · " + (log.admin_name || "System");

            row.append(action, details, metadata);
            content.appendChild(row);
        });

        showDialog("Administration Logs", content);

    } catch (error) {
        alert(error.message);
    }
};

/* MOBILE NAVIGATION */

function setupMobileNavigation() {
    if (mobileNavigationReady) return;

    const topbar = document.querySelector(".topbar");
    const layout = document.querySelector(".layout");

    if (!topbar || !layout) return;

    mobileNavigationReady = true;

    const menuButton = document.createElement("button");
    menuButton.type = "button";
    menuButton.id = "mobile-menu-button";
    menuButton.className = "mobile-menu-button";
    menuButton.textContent = "☰";
    menuButton.setAttribute("aria-label", "Open navigation menu");
    menuButton.setAttribute("aria-expanded", "false");

    const backdrop = document.createElement("div");
    backdrop.id = "mobile-sidebar-backdrop";
    backdrop.className = "mobile-sidebar-backdrop";

    topbar.insertBefore(menuButton, topbar.firstChild);
    layout.appendChild(backdrop);

    menuButton.onclick = () => {
        if (layout.classList.contains("mobile-sidebar-open")) {
            closeMobileSidebar();
        } else {
            openMobileSidebar();
        }
    };

    backdrop.onclick = closeMobileSidebar;

    const sidebar = document.querySelector(".sidebar");

    if (sidebar) {
        sidebar.addEventListener("click", event => {
            if (event.target.closest("button")) {
                closeMobileSidebar();
            }
        });
    }

    document.addEventListener("keydown", event => {
        if (event.key === "Escape") {
            closeMobileSidebar();
        }
    });

    const media = window.matchMedia("(min-width: 701px)");

    const handleScreenChange = () => {
        if (media.matches) closeMobileSidebar();
    };

    if (media.addEventListener) {
        media.addEventListener("change", handleScreenChange);
    } else {
        media.addListener(handleScreenChange);
    }
}

function openMobileSidebar() {
    const layout = document.querySelector(".layout");
    if (!layout) return;

    layout.classList.add("mobile-sidebar-open");

    const button = $("mobile-menu-button");

    if (button) {
        button.setAttribute("aria-expanded", "true");
        button.setAttribute("aria-label", "Close navigation menu");
    }
}

function closeMobileSidebar() {
    const layout = document.querySelector(".layout");
    if (!layout) return;

    layout.classList.remove("mobile-sidebar-open");

    const button = $("mobile-menu-button");

    if (button) {
        button.setAttribute("aria-expanded", "false");
        button.setAttribute("aria-label", "Open navigation menu");
    }
}

window.openMobileSidebar = openMobileSidebar;
window.closeMobileSidebar = closeMobileSidebar;

/* LOGOUT */

$("logout-button").onclick = async () => {
    try {
        await post("/logout");
    } catch (error) {}

    clearInterval(pollTimer);
    clearInterval(heartbeatTimer);
    clearInterval(roomSyncTimer);
    clearInterval(conversationSyncTimer);

    me = null;
    location.reload();
};

/* INITIALISE */

setupImageControls();
setupSettings();

document.addEventListener("DOMContentLoaded", restoreSession);
