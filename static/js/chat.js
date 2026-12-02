(() => {
  "use strict";

  const app = document.getElementById("app");
  if (!app) return;

  const myId = Number(app.dataset.me);
  let myName = app.dataset.meName || "You";
  let myUsername = app.dataset.meUsername || "";

  const socket = io({
    transports: ["polling", "websocket"]
  });

  const $ = selector => document.querySelector(selector);
  const $$ = selector => [...document.querySelectorAll(selector)];

  const userList = $("#userList");
  const messages = $("#messages");
  const input = $("#messageInput");
  const sendButton = $("#sendBtn");
  const composer = $("#composer");

  const activeName = $("#activeName");
  const activeAvatar = $("#activeAvatar");
  const activeStatus = $("#activeStatus");
  const typingLine = $("#typingLine");

  const onlineUsers = new Set();

  let selectedUser = null;
  let selectedGroup = null;
  let typingTimer = null;
  let toastTimer = null;
  let currentGroupDetails = null;


  // ======================================
  // HELPERS
  // ======================================

  function escapeHTML(value) {
    return String(value ?? "").replace(/[&<>"']/g, character => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;"
    })[character]);
  }

  function formatTime(value) {
    const date = new Date(value);

    if (Number.isNaN(date.getTime())) return "";

    return date.toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit"
    });
  }

  function csrfToken() {
    return $('meta[name="csrf-token"]')?.content || "";
  }

  async function api(url, options = {}) {
    const headers = {
      "Accept": "application/json",
      ...(options.headers || {})
    };

    if (options.method && options.method !== "GET") {
      headers["X-CSRF-Token"] = csrfToken();
    }

    const response = await fetch(url, {
      credentials: "same-origin",
      ...options,
      headers
    });

    let data = {};

    try {
      data = await response.json();
    } catch (_) {}

    if (!response.ok) {
      throw new Error(data.error || "Something went wrong.");
    }

    return data;
  }

  function showToast(message) {
    const toast = $("#toast");
    if (!toast) return;

    toast.textContent = message;
    toast.classList.add("show");

    clearTimeout(toastTimer);

    toastTimer = setTimeout(() => {
      toast.classList.remove("show");
    }, 2600);
  }

  function scrollToBottom() {
    messages.scrollTop = messages.scrollHeight;
  }

  function showEmptyConversation() {
    messages.innerHTML = `
      <div class="welcome">
        <div class="welcome-symbol">✳</div>
        <span class="eyebrow">A FRESH CONVERSATION</span>
        <h2>Say <span>hello.</span></h2>
        <p>Your messages will appear here.</p>
      </div>
    `;
  }

  function resetSelection() {
    selectedUser = null;
    selectedGroup = null;

    input.disabled = true;
    sendButton.disabled = true;
    input.value = "";
    input.placeholder = "Choose a conversation...";

    activeName.textContent = "Your conversations";
    activeAvatar.textContent = "C";
    activeStatus.textContent = "Select someone to start chatting";

    typingLine.textContent = "";

    $("#groupSettingsBtn").hidden = true;

    $("#profileEmpty").hidden = false;
    $("#contactProfile").hidden = true;

    showEmptyConversation();

    $$(".user-item, .group-item").forEach(item => {
      item.classList.remove("active");
    });
  }


  // ======================================
  // AVATARS
  // ======================================

  function setAvatar(element, name, imageUrl) {
    if (!element) return;

    if (imageUrl) {
      element.innerHTML = `<img src="${escapeHTML(imageUrl)}" alt="">`;
    } else {
      element.textContent =
        String(name || "?").trim().charAt(0).toUpperCase() || "?";
    }
  }


  // ======================================
  // DISPLAY MESSAGES
  // ======================================

  function displayMessage(message) {
    if (
      messages.querySelector(
        `[data-message-id="${Number(message.id)}"]`
      )
    ) return;

    const mine = Number(message.sender_id) === myId;

    const row = document.createElement("article");
    row.className = "message-row" + (mine ? " mine" : "");
    row.dataset.messageId = String(message.id);

    const name = mine
      ? myName
      : (message.sender_name || selectedUser?.name || "Contact");

    const initial = name.trim().charAt(0).toUpperCase() || "?";

    row.innerHTML = `
      <div class="message-avatar">${escapeHTML(initial)}</div>
      <div class="bubble-wrap">
        <div class="bubble">
          ${escapeHTML(message.body).replace(/\n/g, "<br>")}
        </div>
        <div class="message-time">
          ${mine ? "You" : escapeHTML(name)}
          <span>·</span>
          ${escapeHTML(formatTime(message.created_at))}
        </div>
      </div>
    `;

    messages.appendChild(row);
  }


  // ======================================
  // LOAD PRIVATE MESSAGES
  // ======================================

  async function loadMessages() {
    if (!selectedUser) return;

    messages.innerHTML = `
      <div class="loading-state">Loading conversation…</div>
    `;

    try {
      const data = await api(
        `/api/messages/${selectedUser.id}`
      );

      if (!selectedUser) return;

      messages.innerHTML = "";

      if (!data.length) {
        showEmptyConversation();
      } else {
        data.forEach(displayMessage);
      }

      scrollToBottom();

    } catch (error) {
      messages.innerHTML = `
        <div class="error-state">
          Could not load this conversation. Please try again.
        </div>
      `;

      console.error(error);
    }
  }


  // ======================================
  // SELECT PRIVATE CONTACT
  // ======================================

  async function selectUser(button) {
    const id = Number(button.dataset.id);

    if (!Number.isSafeInteger(id)) return;

    selectedGroup = null;

    selectedUser = {
      id,
      name: button.dataset.display ||
        button.querySelector("b")?.textContent ||
        "Contact",
      username: button.dataset.username || "",
      status: button.dataset.status || "",
      avatar: button.dataset.avatar || ""
    };

    $$(".user-item, .group-item").forEach(item => {
      item.classList.toggle(
        "active",
        item === button
      );
    });

    activeName.textContent = selectedUser.name;
    setAvatar(activeAvatar, selectedUser.name, selectedUser.avatar);

    activeStatus.textContent = onlineUsers.has(id)
      ? "Online now"
      : "@" + selectedUser.username;

    input.disabled = false;
    sendButton.disabled = false;
    input.placeholder = "Message " + selectedUser.name + "…";

    typingLine.textContent = "";

    $("#groupSettingsBtn").hidden = true;

    $("#profileEmpty").hidden = true;
    $("#contactProfile").hidden = false;

    setAvatar(
      $("#profileAvatar"),
      selectedUser.name,
      selectedUser.avatar
    );

    $("#profileName").textContent = selectedUser.name;
    $("#profileUsername").textContent =
      "@" + selectedUser.username;

    $("#profileStatus").textContent =
      onlineUsers.has(id) ? "Online now" : "Offline";

    $("#profileUserStatus").textContent =
      selectedUser.status || "No status";

    $("#profilePresence").classList.toggle(
      "online",
      onlineUsers.has(id)
    );

    await loadMessages();

    input.focus();
  }

  userList?.addEventListener("click", event => {
    const button = event.target.closest(".user-item");
    if (button) selectUser(button);
  });


  // ======================================
  // SEARCH CONTACTS
  // ======================================

  $("#userSearch")?.addEventListener("input", event => {
    const query = event.target.value.trim().toLowerCase();

    $$(".user-item").forEach(button => {
      const searchable =
        `${button.dataset.name || ""} ${button.dataset.username || ""}`;

      button.hidden = !searchable.includes(query);
    });
  });

  $("#newChatBtn")?.addEventListener("click", () => {
    setView("friends");
    $("#userSearch").focus();
    $("#userSearch").placeholder = "Search for someone...";
  });


  // ======================================
  // NAVIGATION
  // ======================================

  function setView(view) {
    const groups = view === "groups";

    $("#userList").hidden = groups;
    $("#groupsView").hidden = !groups;

    $("#contactsTitle").textContent = groups
      ? "YOUR GROUPS"
      : view === "friends"
        ? "PEOPLE"
        : "YOUR PEOPLE";

    $("#userSearch").disabled = groups;

    $("#userSearch").placeholder = groups
      ? "Search disabled in groups"
      : "Search people...";

    $$("[data-view]").forEach(button => {
      button.classList.toggle(
        "active",
        button.dataset.view === view
      );
    });

    if (groups) {
      loadGroups();
    }
  }

  $$("[data-view]").forEach(button => {
    button.addEventListener("click", () => {
      setView(button.dataset.view);
    });
  });


  // ======================================
  // SEND PRIVATE MESSAGE
  // ======================================

  composer.addEventListener("submit", event => {
    event.preventDefault();

    const body = input.value.trim();

    if (!body) return;

    if (selectedUser) {
      if (!socket.connected) {
        typingLine.textContent = "Reconnecting…";
        return;
      }

      socket.emit("send_message", {
        recipient_id: selectedUser.id,
        body
      });

    } else if (selectedGroup) {
      if (!socket.connected) {
        typingLine.textContent = "Reconnecting…";
        return;
      }

      socket.emit("send_group_message", {
        group_id: selectedGroup.id,
        body
      });

    } else {
      return;
    }

    input.value = "";
    input.focus();
  });

  input.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      composer.requestSubmit();
    }
  });


  // ======================================
  // TYPING
  // ======================================

  input.addEventListener("input", () => {
    if (!socket.connected) return;

    if (selectedUser) {
      socket.emit("typing", {
        recipient_id: selectedUser.id
      });
    }

    if (selectedGroup) {
      socket.emit("group_typing", {
        group_id: selectedGroup.id
      });
    }
  });


  // ======================================
  // RECEIVE PRIVATE MESSAGE
  // ======================================

  socket.on("new_message", message => {
    if (!selectedUser) return;

    const belongsToConversation = (
      Number(message.sender_id) === myId &&
      Number(message.recipient_id) === selectedUser.id
    ) || (
      Number(message.sender_id) === selectedUser.id &&
      Number(message.recipient_id) === myId
    );

    if (!belongsToConversation) return;

    messages.querySelector(".welcome")?.remove();
    messages.querySelector(".loading-state")?.remove();

    displayMessage(message);
    scrollToBottom();
  });


  // ======================================
  // ONLINE STATUS
  // ======================================

  function updatePresence(id) {
    const online = onlineUsers.has(Number(id));

    const contact = document.querySelector(
      `.user-item[data-id="${Number(id)}"]`
    );

    if (contact) {
      const dot = contact.querySelector(".presence-dot");
      dot?.classList.toggle("online", online);
    }

    if (selectedUser && selectedUser.id === Number(id)) {
      activeStatus.textContent = online
        ? "Online now"
        : "@" + selectedUser.username;

      $("#profileStatus").textContent =
        online ? "Online now" : "Offline";

      $("#profilePresence").classList.toggle("online", online);
    }
  }

  socket.on("presence", data => {
    const id = Number(data.user_id);

    if (data.online) {
      onlineUsers.add(id);
    } else {
      onlineUsers.delete(id);
    }

    updatePresence(id);
  });


  // ======================================
  // PRIVATE TYPING INDICATOR
  // ======================================

  socket.on("typing", data => {
    if (
      !selectedUser ||
      selectedUser.id !== Number(data.user_id)
    ) return;

    typingLine.textContent =
      data.display_name + " is typing…";

    clearTimeout(typingTimer);

    typingTimer = setTimeout(() => {
      typingLine.textContent = "";
    }, 1700);
  });


  // ======================================
  // GROUPS: LOAD GROUP LIST
  // ======================================

  async function loadGroups() {
    const list = $("#groupList");
    const empty = $("#groupsEmpty");

    list.innerHTML = `
      <div class="loading-state">Loading groups…</div>
    `;

    try {
      const groups = await api("/api/groups");

      list.innerHTML = "";

      empty.hidden = groups.length > 0;

      groups.forEach(group => {
        const button = document.createElement("button");

        button.type = "button";
        button.className = "group-item";
        button.dataset.id = group.id;
        button.dataset.name = group.name;

        button.innerHTML = `
          <span class="group-avatar">◫</span>
          <span class="user-meta">
            <b>${escapeHTML(group.name)}</b>
            <small>${group.member_count} members</small>
          </span>
        `;

        if (
          selectedGroup &&
          selectedGroup.id === Number(group.id)
        ) {
          button.classList.add("active");
        }

        button.addEventListener("click", () => {
          selectGroup(group);
        });

        list.appendChild(button);
      });

    } catch (error) {
      list.innerHTML = `
        <div class="error-state">${escapeHTML(error.message)}</div>
      `;
    }
  }


  // ======================================
  // SELECT GROUP
  // ======================================

  async function selectGroup(group) {
    selectedUser = null;

    selectedGroup = {
      id: Number(group.id),
      name: group.name
    };

    $$(".user-item, .group-item").forEach(item => {
      item.classList.toggle(
        "active",
        Number(item.dataset.id) === selectedGroup.id &&
        item.classList.contains("group-item")
      );
    });

    activeName.textContent = group.name;
    activeAvatar.textContent = "◫";
    activeStatus.textContent =
      `${group.member_count || ""} group members`;

    input.disabled = false;
    sendButton.disabled = false;
    input.placeholder = "Message " + group.name + "…";

    typingLine.textContent = "";

    $("#groupSettingsBtn").hidden = false;

    $("#profileEmpty").hidden = false;
    $("#contactProfile").hidden = true;

    await loadGroupMessages();

    input.focus();
  }


  // ======================================
  // LOAD GROUP MESSAGES
  // ======================================

  async function loadGroupMessages() {
    if (!selectedGroup) return;

    const groupId = selectedGroup.id;

    messages.innerHTML = `
      <div class="loading-state">Loading group messages…</div>
    `;

    try {
      const data = await api(
        `/api/groups/${groupId}/messages`
      );

      if (!selectedGroup || selectedGroup.id !== groupId) return;

      messages.innerHTML = "";

      if (!data.length) {
        showEmptyConversation();
      } else {
        data.forEach(displayMessage);
      }

      scrollToBottom();

    } catch (error) {
      messages.innerHTML = `
        <div class="error-state">
          ${escapeHTML(error.message)}
        </div>
      `;
    }
  }


  // ======================================
  // CREATE GROUP MODAL
  // ======================================

  function openModal(id) {
    const modal = $("#" + id);
    if (modal) modal.hidden = false;
  }

  function closeModal(id) {
    const modal = $("#" + id);
    if (modal) modal.hidden = true;
  }

  $("#newGroupBtn")?.addEventListener("click", () => {
    $("#groupNameInput").value = "";
    $("#groupMessage").textContent = "";

    $$(".create-member-checkbox").forEach(box => {
      box.checked = false;
    });

    openModal("groupModal");
  });


  // ======================================
  // CREATE GROUP
  // ======================================

  $("#createGroupBtn")?.addEventListener("click", async () => {
    const name = $("#groupNameInput").value.trim();

    const memberIds = $$(".create-member-checkbox:checked")
      .map(box => Number(box.value));

    const message = $("#groupMessage");
    const button = $("#createGroupBtn");

    if (name.length < 2 || name.length > 50) {
      message.textContent =
        "Group name must be 2-50 characters.";
      return;
    }

    if (!memberIds.length) {
      message.textContent =
        "Select at least one person.";
      return;
    }

    button.disabled = true;
    message.textContent = "Creating group…";

    try {
      const result = await api("/api/groups", {
        method: "POST",
        headers: {
          "Content-Type": "application/json"
        },
        body: JSON.stringify({
          name,
          member_ids: memberIds
        })
      });

      closeModal("groupModal");

      setView("groups");

      await loadGroups();

      const group = {
        id: result.id,
        name: result.name,
        member_count: result.member_count
      };

      await selectGroup(group);

      showToast("Group created!");

    } catch (error) {
      message.textContent = error.message;

    } finally {
      button.disabled = false;
    }
  });


  // ======================================
  // GROUP SETTINGS
  // ======================================

  $("#groupSettingsBtn")?.addEventListener("click", () => {
    if (selectedGroup) {
      openGroupSettings();
    }
  });

  async function openGroupSettings() {
    if (!selectedGroup) return;

    const groupId = selectedGroup.id;

    $("#groupSettingsMessage").textContent = "";
    $("#settingsGroupName").value = selectedGroup.name;

    $("#groupMembersList").innerHTML = "Loading members…";
    $("#addMembersList").innerHTML = "";

    openModal("groupSettingsModal");

    try {
      const details = await api(`/api/groups/${groupId}`);

      currentGroupDetails = details;

      $("#settingsGroupName").value = details.group.name;

      $("#groupMembersList").innerHTML = "";

      details.members.forEach(member => {
        const row = document.createElement("div");
        row.className = "member-option";

        row.innerHTML = `
          <span class="member-option-avatar">
            ${escapeHTML(member.display_name.charAt(0).toUpperCase())}
          </span>
          <span>
            <b>${escapeHTML(member.display_name)}</b>
            <small>@${escapeHTML(member.username)}</small>
          </span>
        `;

        $("#groupMembersList").appendChild(row);
      });

      const existingIds = new Set(
        details.members.map(member => Number(member.id))
      );

      $("#addMembersList").innerHTML = "";

      $$(".user-item").forEach(contact => {
        const id = Number(contact.dataset.id);

        if (existingIds.has(id)) return;

        const label = document.createElement("label");
        label.className = "member-option";

        label.innerHTML = `
          <input type="checkbox" value="${id}" class="add-member-checkbox">
          <span class="member-option-avatar">
            ${escapeHTML(contact.dataset.display.charAt(0).toUpperCase())}
          </span>
          <span>
            <b>${escapeHTML(contact.dataset.display)}</b>
            <small>@${escapeHTML(contact.dataset.username)}</small>
          </span>
        `;

        $("#addMembersList").appendChild(label);
      });

      $("#deleteGroupBtn").hidden = !details.is_creator;

    } catch (error) {
      $("#groupSettingsMessage").textContent = error.message;
    }
  }


  // ======================================
  // SAVE GROUP NAME
  // ======================================

  $("#saveGroupNameBtn")?.addEventListener("click", async () => {
    if (!selectedGroup) return;

    const name = $("#settingsGroupName").value.trim();
    const message = $("#groupSettingsMessage");

    try {
      const result = await api(
        `/api/groups/${selectedGroup.id}/settings`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json"
          },
          body: JSON.stringify({ name })
        }
      );

      selectedGroup.name = result.name;
      activeName.textContent = result.name;

      await loadGroups();

      message.textContent = "Group name updated.";
      showToast("Group name updated.");

    } catch (error) {
      message.textContent = error.message;
    }
  });


  // ======================================
  // ADD GROUP MEMBERS
  // ======================================

  $("#addMembersBtn")?.addEventListener("click", async () => {
    if (!selectedGroup) return;

    const memberIds = $$(".add-member-checkbox:checked")
      .map(box => Number(box.value));

    const message = $("#groupSettingsMessage");

    if (!memberIds.length) {
      message.textContent = "Select at least one person.";
      return;
    }

    try {
      await api(
        `/api/groups/${selectedGroup.id}/members`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json"
          },
          body: JSON.stringify({
            member_ids: memberIds
          })
        }
      );

      message.textContent = "Members added.";
      showToast("Members added to group.");

      await openGroupSettings();
      await loadGroups();

    } catch (error) {
      message.textContent = error.message;
    }
  });


  // ======================================
  // LEAVE GROUP
  // ======================================

  $("#leaveGroupBtn")?.addEventListener("click", async () => {
    if (!selectedGroup) return;

    if (!confirm("Are you sure you want to leave this group?")) {
      return;
    }

    try {
      await api(
        `/api/groups/${selectedGroup.id}/leave`,
        { method: "POST" }
      );

      closeModal("groupSettingsModal");
      resetSelection();
      await loadGroups();

      showToast("You left the group.");

    } catch (error) {
      $("#groupSettingsMessage").textContent = error.message;
    }
  });


  // ======================================
  // DELETE GROUP
  // ======================================

  $("#deleteGroupBtn")?.addEventListener("click", async () => {
    if (!selectedGroup) return;

    if (!confirm("Delete this group and its messages permanently?")) {
      return;
    }

    try {
      await api(
        `/api/groups/${selectedGroup.id}`,
        { method: "DELETE" }
      );

      closeModal("groupSettingsModal");
      resetSelection();
      await loadGroups();

      showToast("Group deleted.");

    } catch (error) {
      $("#groupSettingsMessage").textContent = error.message;
    }
  });


  // ======================================
  // RECEIVE GROUP MESSAGE
  // ======================================

  socket.on("new_group_message", message => {
    if (
      !selectedGroup ||
      selectedGroup.id !== Number(message.group_id)
    ) return;

    messages.querySelector(".welcome")?.remove();
    messages.querySelector(".loading-state")?.remove();

    displayMessage(message);
    scrollToBottom();
  });


  socket.on("group_updated", async data => {
    await loadGroups();

    if (
      selectedGroup &&
      selectedGroup.id === Number(data.group_id)
    ) {
      if (data.name) {
        selectedGroup.name = data.name;
        activeName.textContent = data.name;
      }

      if ($("#groupSettingsModal") &&
          !$("#groupSettingsModal").hidden) {
        await openGroupSettings();
      }
    }
  });


  socket.on("group_typing", data => {
    if (
      !selectedGroup ||
      selectedGroup.id !== Number(data.group_id)
    ) return;

    typingLine.textContent =
      data.display_name + " is typing…";

    clearTimeout(typingTimer);

    typingTimer = setTimeout(() => {
      typingLine.textContent = "";
    }, 1700);
  });


  // ======================================
  // CLOSE MODALS
  // ======================================

  $$("[data-close]").forEach(button => {
    button.addEventListener("click", () => {
      closeModal(button.dataset.close);
    });
  });

  $$(".modal-backdrop").forEach(modal => {
    modal.addEventListener("click", event => {
      if (event.target === modal) {
        modal.hidden = true;
      }
    });
  });


  // ======================================
  // THEME
  // ======================================

  function toggleTheme() {
    document.body.classList.toggle("light");

    const theme = document.body.classList.contains("light")
      ? "light"
      : "dark";

    try {
      localStorage.setItem("chatz-theme", theme);
    } catch (_) {}
  }

  try {
    if (localStorage.getItem("chatz-theme") === "light") {
      document.body.classList.add("light");
    }
  } catch (_) {}

  $("#themeBtn")?.addEventListener("click", toggleTheme);
  $("#themeBtnMobile")?.addEventListener("click", toggleTheme);


  // ======================================
  // PROFILE MODAL
  // ======================================

  const profileModal = $("#profileModal");

  function openProfileModal() {
    $("#usernameInput").value = myUsername;
    $("#displayNameInput").value = myName;
    $("#statusInput").value =
      $("#profileUserStatus").textContent === "No status"
        ? ""
        : $("#profileUserStatus").textContent;

    $("#avatarInput").value = "";
    $("#profileMessage").textContent = "";

    profileModal.hidden = false;
    $("#usernameInput").focus();
  }

  function closeProfileModal() {
    profileModal.hidden = true;
  }

  $("#profileBtn")?.addEventListener("click", openProfileModal);

  $("#closeProfileModal")?.addEventListener(
    "click",
    closeProfileModal
  );

  $("#cancelProfile")?.addEventListener(
    "click",
    closeProfileModal
  );


  // ======================================
  // SAVE PROFILE
  // ======================================

  $("#saveProfile")?.addEventListener("click", async () => {
    const username = $("#usernameInput").value.trim();
    const displayName = $("#displayNameInput").value.trim();
    const status = $("#statusInput").value.trim();
    const image = $("#avatarInput").files[0];

    const message = $("#profileMessage");
    const button = $("#saveProfile");

    if (!/^[A-Za-z0-9_]{3,24}$/.test(username)) {
      message.textContent =
        "Username must be 3-24 letters, numbers or underscores.";
      return;
    }

    if (displayName.length < 2 || displayName.length > 40) {
      message.textContent =
        "Display name must be 2-40 characters.";
      return;
    }

    if (status.length > 100) {
      message.textContent =
        "Status must be 100 characters or fewer.";
      return;
    }

    if (image && image.size > 8 * 1024 * 1024) {
      message.textContent = "Image must be smaller than 8 MB.";
      return;
    }

    const formData = new FormData();

    formData.append("username", username);
    formData.append("display_name", displayName);
    formData.append("status", status);

    if (image) {
      formData.append("avatar", image);
    }

    button.disabled = true;
    message.textContent = "Saving…";

    try {
      const result = await api("/api/profile", {
        method: "POST",
        body: formData
      });

      myName = result.display_name;
      myUsername = result.username;

      app.dataset.meName = result.display_name;
      app.dataset.meUsername = result.username;

      $("#myDisplayName").textContent = result.display_name;
      $("#myUsername").textContent = "@" + result.username;

      setAvatar($("#myAvatar"), result.display_name, result.avatar);

      $$(".user-item").forEach(item => {
        if (Number(item.dataset.id) === myId) return;
      });

      message.textContent = "Profile updated.";

      showToast("Your profile has been updated.");

      setTimeout(closeProfileModal, 650);

    } catch (error) {
      message.textContent = error.message;

    } finally {
      button.disabled = false;
    }
  });


  // ======================================
  // KEYBOARD SHORTCUTS
  // ======================================

  document.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      $$(".modal-backdrop").forEach(modal => {
        modal.hidden = true;
      });
    }

    if (
      event.key === "/" &&
      !["INPUT", "TEXTAREA"].includes(
        document.activeElement.tagName
      )
    ) {
      event.preventDefault();
      $("#userSearch").focus();
    }
  });


  // ======================================
  // CONNECTION
  // ======================================

  socket.on("connect", () => {
    console.info("CHATZ connected.");
    typingLine.textContent = "";
  });

  socket.on("disconnect", () => {
    typingLine.textContent = "Reconnecting…";
  });

  socket.on("connect_error", error => {
    typingLine.textContent =
      "Connection issue. Trying to reconnect…";

    console.error("Socket connection:", error);
  });


  // ======================================
  // INITIAL STATE
  // ======================================

  resetSelection();

})();