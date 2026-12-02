
(() => {
  const app = document.getElementById("app");

  if (!app || typeof io === "undefined") return;

  const me = Number(app.dataset.me);

  const csrf =
    document.querySelector('meta[name="csrf-token"]')?.content || "";

  const socket = io();

  const $ = id => document.getElementById(id);

  let activeType = null;
  let activeId = null;

  let groups = [];
  let contacts = [];

  let typingTimer = null;
  let searchTimer = null;
  let chatRequest = 0;
  let toastTimer = null;

  // ======================================
  // HELPERS
  // ======================================

  const escapeHTML = value =>
    String(value ?? "").replace(/[&<>"']/g, char => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#039;"
    })[char]);

  async function api(url, options = {}) {
    const headers = {
      "X-CSRF-Token": csrf,
      ...(options.headers || {})
    };

    if (
      options.body &&
      !(options.body instanceof FormData)
    ) {
      headers["Content-Type"] = "application/json";
    }

    const response = await fetch(url, {
      ...options,
      headers,
      credentials: "same-origin"
    });

    const data = await response.json().catch(() => ({}));

    if (!response.ok) {
      throw new Error(
        data.error || "Something went wrong."
      );
    }

    return data;
  }

  function toast(message) {
    const element = $("toast");

    if (!element) return;

    element.textContent = message;
    element.classList.add("show");

    clearTimeout(toastTimer);

    toastTimer = setTimeout(() => {
      element.classList.remove("show");
    }, 2800);
  }

  function showModal(id) {
    const modal = $(id);

    if (!modal) return;

    modal.hidden = false;
    document.body.classList.add("modal-open");
  }

  function hideModal(id) {
    const modal = $(id);

    if (!modal) return;

    modal.hidden = true;

    const anyOpen = [
      ...document.querySelectorAll(".modal-backdrop")
    ].some(item => !item.hidden);

    if (!anyOpen) {
      document.body.classList.remove("modal-open");
    }
  }

  function avatarMarkup(person, className = "avatar") {
    if (person.avatar) {
      return `
        <img
          class="${className}"
          src="${escapeHTML(person.avatar)}"
          alt=""
        >
      `;
    }

    const initial = (
      person.display_name ||
      person.name ||
      "?"
    ).charAt(0).toUpperCase();

    return `
      <span class="${className}">
        ${escapeHTML(initial)}
      </span>
    `;
  }

  function formatMessageTime(createdAt) {
    if (!createdAt) return "";

    const date = new Date(createdAt);

    if (Number.isNaN(date.getTime())) return "";

    return date.toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit"
    });
  }

  function getMessageRow(messageId) {
    return document.querySelector(
      `.message-row[data-message-id="${Number(messageId)}"]`
    );
  }

  // ======================================
  // MESSAGE EDIT / DELETE
  // ======================================

  function updateMessageContent(row, body, editedAt = null) {
    if (!row) return;

    const textElement = row.querySelector(".message-text");

    if (!textElement) return;

    textElement.textContent = String(body ?? "");

    let editedLabel = row.querySelector(".message-edited");

    if (editedAt) {
      if (!editedLabel) {
        editedLabel = document.createElement("small");
        editedLabel.className = "message-edited";

        const timeElement = row.querySelector(".message-time");

        if (timeElement) {
          timeElement.before(editedLabel);
        } else {
          row.querySelector(".message-bubble")?.appendChild(
            editedLabel
          );
        }
      }

      editedLabel.textContent = "Edited";

    } else if (editedLabel) {
      editedLabel.remove();
    }
  }

  function addMessageActions(row, message, isGroup = false) {
    if (!row || Number(message.sender_id) !== me) return;

    const messageId = Number(message.id);

    if (!messageId) return;

    const bubble = row.querySelector(".message-bubble");

    if (!bubble || bubble.querySelector(".message-actions")) {
      return;
    }

    const actions = document.createElement("div");

    actions.className = "message-actions";

    const editButton = document.createElement("button");

    editButton.type = "button";
    editButton.className = "message-edit-btn";
    editButton.textContent = "Edit";
    editButton.setAttribute("aria-label", "Edit message");

    editButton.addEventListener("click", () => {
      editMessage(
        messageId,
        isGroup ? "group" : "user"
      );
    });

    const deleteButton = document.createElement("button");

    deleteButton.type = "button";
    deleteButton.className = "message-delete-btn";
    deleteButton.textContent = "Delete";
    deleteButton.setAttribute("aria-label", "Delete message");

    deleteButton.addEventListener("click", () => {
      deleteMessage(
        messageId,
        isGroup ? "group" : "user"
      );
    });

    actions.append(editButton, deleteButton);

    bubble.appendChild(actions);
  }

  async function editMessage(messageId, type) {
    const row = getMessageRow(messageId);

    if (!row) return;

    const textElement = row.querySelector(".message-text");

    if (!textElement) return;

    const currentBody = textElement.textContent;

    const newBody = prompt(
      "Edit your message:",
      currentBody
    );

    if (newBody === null) return;

    const body = newBody.trim();

    if (!body) {
      toast("Message cannot be empty.");
      return;
    }

    if (body.length > 4000) {
      toast("Message cannot exceed 4000 characters.");
      return;
    }

    if (body === currentBody.trim()) return;

    const endpoint = type === "group"
      ? `/api/group-messages/${messageId}`
      : `/api/messages/${messageId}`;

    try {
      const result = await api(endpoint, {
        method: "PATCH",
        body: JSON.stringify({ body })
      });

      const updatedMessage = result.message || result;

      updateMessageContent(
        row,
        updatedMessage.body ?? body,
        updatedMessage.edited_at || new Date().toISOString()
      );

      toast("Message updated.");

    } catch (error) {
      toast(error.message);
    }
  }

  async function deleteMessage(messageId, type) {
    if (!confirm("Are you sure you want to delete this message?")) {
      return;
    }

    const endpoint = type === "group"
      ? `/api/group-messages/${messageId}`
      : `/api/messages/${messageId}`;

    try {
      await api(endpoint, {
        method: "DELETE"
      });

      getMessageRow(messageId)?.remove();

      toast("Message deleted.");

    } catch (error) {
      toast(error.message);
    }
  }

  function handleMessageEdited(data, isGroup = false) {
    if (!data || !data.id) return;

    const row = getMessageRow(data.id);

    if (!row) return;

    if (isGroup) {
      if (
        activeType !== "group" ||
        Number(data.group_id) !== activeId
      ) {
        return;
      }

    } else {
      if (activeType !== "user") return;

      const belongsToChat =
        (
          Number(data.sender_id) === me &&
          Number(data.recipient_id) === activeId
        ) ||
        (
          Number(data.sender_id) === activeId &&
          Number(data.recipient_id) === me
        );

      if (!belongsToChat) return;
    }

    updateMessageContent(
      row,
      data.body,
      data.edited_at || new Date().toISOString()
    );
  }

  function handleMessageDeleted(data, isGroup = false) {
    if (!data || !data.id) return;

    const row = getMessageRow(data.id);

    if (!row) return;

    if (isGroup) {
      if (
        activeType !== "group" ||
        Number(data.group_id) !== activeId
      ) {
        return;
      }

    } else {
      if (activeType !== "user") return;

      const belongsToChat =
        (
          Number(data.sender_id) === me &&
          Number(data.recipient_id) === activeId
        ) ||
        (
          Number(data.sender_id) === activeId &&
          Number(data.recipient_id) === me
        );

      if (!belongsToChat) return;
    }

    row.remove();
  }

  // ======================================
  // MODALS
  // ======================================

  document.querySelectorAll("[data-close]").forEach(button => {
    button.addEventListener("click", () => {
      hideModal(button.dataset.close);
    });
  });

  document.querySelectorAll(".modal-backdrop").forEach(backdrop => {
    backdrop.addEventListener("click", event => {
      if (event.target === backdrop) {
        hideModal(backdrop.id);
      }
    });
  });

  // ======================================
  // CONTACTS
  // ======================================

  function renderContacts(list) {
    contacts = list;

    const container = $("userList");

    if (!container) return;

    $("contactCount").textContent = list.length;

    if (!list.length) {
      container.innerHTML = `
        <div class="empty-users">
          <span class="empty-icon">✳</span>
          <b>No people found</b>
          <p>Try another username.</p>
        </div>
      `;

      return;
    }

    container.innerHTML = list.map(person => `
      <button
        class="user-item ${activeType === "user" &&
        activeId === Number(person.id)
        ? "selected"
        : ""
      }"
        type="button"
        data-id="${Number(person.id)}"
        data-display="${escapeHTML(person.display_name)}"
        data-username="${escapeHTML(person.username)}"
        data-status="${escapeHTML(person.status || "")}"
        data-avatar="${escapeHTML(person.avatar || "")}"
      >
        ${avatarMarkup(person)}

        <span class="user-meta">
          <b>${escapeHTML(person.display_name)}</b>
          <small>@${escapeHTML(person.username)}</small>
        </span>

        <i class="presence-dot"></i>
      </button>
    `).join("");
  }

  async function loadContacts(query = "") {
    try {
      const results = await api(
        `/api/users/search?q=${encodeURIComponent(query)}`
      );

      renderContacts(results);

    } catch (error) {
      toast(error.message);
    }
  }

  $("userList").addEventListener("click", event => {
    const button = event.target.closest(".user-item");

    if (!button) return;

    selectUser({
      id: Number(button.dataset.id),
      display_name: button.dataset.display,
      username: button.dataset.username,
      status: button.dataset.status,
      avatar: button.dataset.avatar
    });
  });

  $("userSearch").addEventListener("input", event => {
    clearTimeout(searchTimer);

    const query = event.target.value.trim();

    searchTimer = setTimeout(() => {
      loadContacts(query);
    }, 220);
  });

  $("newChatBtn").addEventListener("click", () => {
    switchView("friends");
    $("userSearch").focus();
  });

  // ======================================
  // CHAT HEADER
  // ======================================

  function setActiveHeader(name, subtitle, avatar) {
    $("activeName").textContent = name;
    $("activeStatus").textContent = subtitle;

    const element = $("activeAvatar");

    if (avatar) {
      element.innerHTML = `
        <img src="${escapeHTML(avatar)}" alt="">
      `;
    } else {
      element.textContent =
        (name || "?").charAt(0).toUpperCase();
    }
  }

  function clearMessages() {
    $("messages").innerHTML = "";
    $("typingLine").textContent = "";
  }

  function showWelcome() {
    chatRequest++;

    activeType = null;
    activeId = null;

    clearMessages();

    $("messages").innerHTML = `
      <div class="welcome" id="welcome">
        <div class="welcome-symbol">✳</div>

        <span class="eyebrow">WELCOME TO CHATZ</span>

        <h2>
          Good conversations<br>
          start with <span>hello.</span>
        </h2>

        <p>
          Choose someone or a group to start a conversation.
        </p>
      </div>
    `;

    setActiveHeader(
      "Your conversations",
      "Select someone to start chatting",
      ""
    );

    $("messageInput").disabled = true;
    $("sendBtn").disabled = true;

    $("messageInput").placeholder =
      "Choose a conversation...";

    $("groupSettingsBtn").hidden = true;

    $("profileEmpty").hidden = false;
    $("contactProfile").hidden = true;

    document.querySelectorAll(".user-item").forEach(item => {
      item.classList.remove("selected");
    });

    renderGroups();
  }

  // ======================================
  // MESSAGE DISPLAY
  // ======================================

  function renderMessage(message, isGroup = false) {
    const container = $("messages");

    if (!message || !container) return;

    $("welcome")?.remove();

    // Prevent duplicate messages from socket and API responses.
    if (message.id && getMessageRow(message.id)) {
      return;
    }

    const mine =
      Number(message.sender_id) === me;

    const row = document.createElement("div");

    row.className = `
      message-row
      ${mine ? "mine" : "theirs"}
    `;

    if (message.id) {
      row.dataset.messageId = Number(message.id);
    }

    const author = isGroup && !mine
      ? `
        <small class="message-author">
          ${escapeHTML(message.display_name || "User")}
        </small>
      `
      : "";

    const time = formatMessageTime(message.created_at);

    row.innerHTML = `
      <div class="message-bubble">
        ${author}

        <div class="message-text"></div>

        ${message.edited_at
        ? '<small class="message-edited">Edited</small>'
        : ""
      }

        <small class="message-time">
          ${escapeHTML(time)}
        </small>
      </div>
    `;

    row.querySelector(".message-text").textContent =
      String(message.body ?? "");

    container.appendChild(row);

    addMessageActions(row, message, isGroup);

    container.scrollTop = container.scrollHeight;
  }

  // ======================================
  // OPEN PRIVATE CHAT
  // ======================================

  async function selectUser(person) {
    const requestId = ++chatRequest;

    activeType = "user";
    activeId = Number(person.id);

    document.querySelectorAll(".user-item").forEach(item => {
      item.classList.toggle(
        "selected",
        Number(item.dataset.id) === activeId
      );
    });

    setActiveHeader(
      person.display_name,
      `@${person.username}`,
      person.avatar
    );

    $("messageInput").disabled = false;
    $("sendBtn").disabled = false;

    $("messageInput").placeholder =
      `Message ${person.display_name}...`;

    $("groupSettingsBtn").hidden = true;

    $("profileEmpty").hidden = true;
    $("contactProfile").hidden = false;

    $("profileAvatar").innerHTML =
      avatarMarkup(person, "profile-avatar");

    $("profileName").textContent =
      person.display_name;

    $("profileUsername").textContent =
      `@${person.username}`;

    $("profileUserStatus").textContent =
      person.status || "No status";

    $("profileStatus").textContent =
      "CHATZ member";

    clearMessages();

    try {
      const messages = await api(
        `/api/messages/${person.id}`
      );

      if (
        requestId !== chatRequest ||
        activeType !== "user" ||
        activeId !== Number(person.id)
      ) {
        return;
      }

      messages.forEach(message => {
        renderMessage(message);
      });

    } catch (error) {
      if (requestId === chatRequest) {
        toast(error.message);
      }
    }

    if (requestId === chatRequest) {
      $("messageInput").focus();
    }
  }

  // ======================================
  // GROUPS
  // ======================================

  async function loadGroups() {
    try {
      groups = await api("/api/groups");

      renderGroups();

    } catch (error) {
      toast(error.message);
    }
  }

  function renderGroups() {
    const container = $("groupList");
    const empty = $("groupsEmpty");

    if (!container || !empty) return;

    container.innerHTML = groups.map(group => `
      <button
        class="group-item ${activeType === "group" &&
        activeId === Number(group.id)
        ? "selected"
        : ""
      }"
        type="button"
        data-id="${Number(group.id)}"
      >
        <span class="group-avatar">
          ${escapeHTML(group.name.charAt(0).toUpperCase())}
        </span>

        <span class="user-meta">
          <b>${escapeHTML(group.name)}</b>
          <small>
            ${Number(group.member_count)} members
          </small>
        </span>
      </button>
    `).join("");

    empty.hidden = groups.length > 0;
  }

  $("groupList").addEventListener("click", event => {
    const button = event.target.closest(".group-item");

    if (button) {
      selectGroup(Number(button.dataset.id));
    }
  });

  // ======================================
  // OPEN GROUP CHAT
  // ======================================

  async function selectGroup(groupId) {
    const group = groups.find(
      item => Number(item.id) === Number(groupId)
    );

    if (!group) return;

    const requestId = ++chatRequest;

    activeType = "group";
    activeId = Number(groupId);

    renderGroups();

    setActiveHeader(
      group.name,
      `${group.member_count} members`,
      ""
    );

    $("messageInput").disabled = false;
    $("sendBtn").disabled = false;

    $("messageInput").placeholder =
      `Message ${group.name}...`;

    $("groupSettingsBtn").hidden = false;

    $("profileEmpty").hidden = false;
    $("contactProfile").hidden = true;

    clearMessages();

    try {
      const messages = await api(
        `/api/groups/${groupId}/messages`
      );

      if (
        requestId !== chatRequest ||
        activeType !== "group" ||
        activeId !== Number(groupId)
      ) {
        return;
      }

      messages.forEach(message => {
        renderMessage(message, true);
      });

    } catch (error) {
      if (requestId === chatRequest) {
        toast(error.message);
      }
    }

    if (requestId === chatRequest) {
      $("messageInput").focus();
    }
  }

  // ======================================
  // SWITCH VIEWS
  // ======================================

  function switchView(view) {
    document.querySelectorAll("[data-view]").forEach(button => {
      button.classList.toggle(
        "active",
        button.dataset.view === view
      );
    });

    const showingGroups = view === "groups";

    $("groupsView").hidden = !showingGroups;
    $("userList").hidden = showingGroups;

    document.querySelector(".search-box")
      ?.classList.toggle("muted", showingGroups);

    $("contactsTitle").textContent =
      showingGroups
        ? "YOUR GROUPS"
        : view === "friends"
          ? "PEOPLE"
          : "YOUR PEOPLE";

    if (showingGroups) {
      loadGroups();
    } else {
      loadContacts($("userSearch").value.trim());
    }
  }

  document.querySelectorAll("[data-view]").forEach(button => {
    button.addEventListener("click", () => {
      switchView(button.dataset.view);
    });
  });

  // ======================================
  // CREATE GROUP
  // ======================================

  $("newGroupBtn").addEventListener("click", () => {
    $("groupNameInput").value = "";
    $("groupMessage").textContent = "";

    document.querySelectorAll(
      ".create-member-checkbox"
    ).forEach(box => {
      box.checked = false;
    });

    showModal("groupModal");
  });

  $("createGroupBtn").addEventListener("click", async () => {
    const name =
      $("groupNameInput").value.trim();

    const member_ids = [
      ...document.querySelectorAll(
        ".create-member-checkbox:checked"
      )
    ].map(box => Number(box.value));

    try {
      const group = await api("/api/groups", {
        method: "POST",
        body: JSON.stringify({
          name,
          member_ids
        })
      });

      hideModal("groupModal");

      await loadGroups();

      switchView("groups");

      await selectGroup(group.id);

      toast("Group created!");

    } catch (error) {
      $("groupMessage").textContent =
        error.message;
    }
  });

  // ======================================
  // GROUP SETTINGS
  // ======================================

  $("groupSettingsBtn").addEventListener(
    "click",
    async () => {

      if (
        activeType !== "group" ||
        !activeId
      ) {
        return;
      }

      const selectedGroupId = activeId;

      try {
        const group = await api(
          `/api/groups/${selectedGroupId}`
        );

        if (
          activeType !== "group" ||
          activeId !== selectedGroupId
        ) {
          return;
        }

        $("settingsGroupName").value =
          group.name;

        $("groupSettingsMessage").textContent = "";

        $("groupMembersList").innerHTML =
          group.members.map(member => `
            <div class="member-option">
              ${avatarMarkup(
                member,
                "member-option-avatar"
              )}

              <span>
                <b>${escapeHTML(member.display_name)}</b>
                <small>
                  @${escapeHTML(member.username)}
                </small>
              </span>
            </div>
          `).join("");

        const existing = new Set(
          group.members.map(member =>
            Number(member.id)
          )
        );

        $("addMembersList").innerHTML =
          contacts
            .filter(person =>
              !existing.has(Number(person.id))
            )
            .map(person => `
              <label class="member-option">
                <input
                  type="checkbox"
                  class="add-member-checkbox"
                  value="${Number(person.id)}"
                >

                ${avatarMarkup(
                  person,
                  "member-option-avatar"
                )}

                <span>
                  <b>${escapeHTML(person.display_name)}</b>
                  <small>
                    @${escapeHTML(person.username)}
                  </small>
                </span>
              </label>
            `).join("");

        const isOwner =
          Number(group.owner_id) === me;

        $("settingsGroupName").disabled =
          !isOwner;

        $("saveGroupNameBtn").hidden =
          !isOwner;

        $("addMembersBtn").hidden =
          !isOwner;

        $("addMembersList").hidden =
          !isOwner;

        $("deleteGroupBtn").hidden =
          !isOwner;

        $("leaveGroupBtn").hidden =
          isOwner;

        showModal("groupSettingsModal");

      } catch (error) {
        toast(error.message);
      }
    }
  );

  // Rename group

  $("saveGroupNameBtn").addEventListener(
    "click",
    async () => {

      const groupId = activeId;

      if (!groupId) return;

      try {
        await api(
          `/api/groups/${groupId}/settings`,
          {
            method: "POST",
            body: JSON.stringify({
              name: $("settingsGroupName").value.trim()
            })
          }
        );

        hideModal("groupSettingsModal");

        await loadGroups();

        await selectGroup(groupId);

        toast("Group name updated.");

      } catch (error) {
        $("groupSettingsMessage").textContent =
          error.message;
      }
    }
  );

  // Add members

  $("addMembersBtn").addEventListener(
    "click",
    async () => {

      const groupId = activeId;

      if (!groupId) return;

      const member_ids = [
        ...document.querySelectorAll(
          ".add-member-checkbox:checked"
        )
      ].map(box => Number(box.value));

      if (!member_ids.length) {
        $("groupSettingsMessage").textContent =
          "Select at least one person.";

        return;
      }

      try {
        await api(
          `/api/groups/${groupId}/members`,
          {
            method: "POST",
            body: JSON.stringify({
              member_ids
            })
          }
        );

        hideModal("groupSettingsModal");

        await loadGroups();

        toast("Members added.");

      } catch (error) {
        $("groupSettingsMessage").textContent =
          error.message;
      }
    }
  );

  // Leave group

  $("leaveGroupBtn").addEventListener(
    "click",
    async () => {

      const groupId = activeId;

      if (
        !groupId ||
        !confirm("Leave this group?")
      ) {
        return;
      }

      try {
        await api(
          `/api/groups/${groupId}/leave`,
          {
            method: "POST"
          }
        );

        hideModal("groupSettingsModal");

        showWelcome();

        await loadGroups();

        toast("You left the group.");

      } catch (error) {
        $("groupSettingsMessage").textContent =
          error.message;
      }
    }
  );

  // Delete group

  $("deleteGroupBtn").addEventListener(
    "click",
    async () => {

      const groupId = activeId;

      if (
        !groupId ||
        !confirm("Delete this group for everyone?")
      ) {
        return;
      }

      try {
        await api(
          `/api/groups/${groupId}`,
          {
            method: "DELETE"
          }
        );

        hideModal("groupSettingsModal");

        showWelcome();

        await loadGroups();

        toast("Group deleted.");

      } catch (error) {
        $("groupSettingsMessage").textContent =
          error.message;
      }
    }
  );

  // ======================================
  // SEND MESSAGES
  // ======================================

  $("composer").addEventListener(
    "submit",
    event => {

      event.preventDefault();

      const body =
        $("messageInput").value.trim();

      if (
        !body ||
        !activeType ||
        !activeId
      ) {
        return;
      }

      if (activeType === "user") {

        socket.emit("send_message", {
          recipient_id: activeId,
          body
        });

      } else {

        socket.emit("send_group_message", {
          group_id: activeId,
          body
        });
      }

      $("messageInput").value = "";
      $("messageInput").style.height = "auto";
    }
  );

  $("messageInput").addEventListener(
    "keydown",
    event => {

      if (
        event.key === "Enter" &&
        !event.shiftKey
      ) {
        event.preventDefault();

        $("composer").requestSubmit();
      }
    }
  );

  $("messageInput").addEventListener(
    "input",
    () => {

      const input = $("messageInput");

      input.style.height = "auto";

      input.style.height =
        `${Math.min(input.scrollHeight, 120)}px`;

      if (!activeType || !activeId) return;

      if (activeType === "user") {

        socket.emit("typing", {
          recipient_id: activeId
        });

      } else {

        socket.emit("group_typing", {
          group_id: activeId
        });
      }
    }
  );

  // ======================================
  // LIVE PRIVATE MESSAGES
  // ======================================

  socket.on("new_message", message => {

    const belongsToOpenChat =
      activeType === "user" &&
      (
        (
          Number(message.sender_id) === me &&
          Number(message.recipient_id) === activeId
        )
        ||
        (
          Number(message.sender_id) === activeId &&
          Number(message.recipient_id) === me
        )
      );

    if (belongsToOpenChat) {
      renderMessage(message);
    }
  });

  // ======================================
  // LIVE GROUP MESSAGES
  // ======================================

  socket.on("new_group_message", message => {

    if (
      activeType === "group" &&
      Number(message.group_id) === activeId
    ) {
      renderMessage(message, true);
    }
  });

  // ======================================
  // LIVE MESSAGE EDIT / DELETE EVENTS
  // ======================================

  socket.on("message_edited", data => {
    handleMessageEdited(data, false);
  });

  socket.on("message_deleted", data => {
    handleMessageDeleted(data, false);
  });

  socket.on("group_message_edited", data => {
    handleMessageEdited(data, true);
  });

  socket.on("group_message_deleted", data => {
    handleMessageDeleted(data, true);
  });

  // ======================================
  // TYPING INDICATORS
  // ======================================

  function showTyping(name) {

    $("typingLine").textContent =
      `${name} is typing...`;

    clearTimeout(typingTimer);

    typingTimer = setTimeout(() => {
      $("typingLine").textContent = "";
    }, 1800);
  }

  socket.on("typing", data => {

    if (
      activeType === "user" &&
      Number(data.user_id) === activeId
    ) {
      showTyping(data.display_name);
    }
  });

  socket.on("group_typing", data => {

    if (
      activeType === "group" &&
      Number(data.group_id) === activeId
    ) {
      showTyping(data.display_name);
    }
  });

  // ======================================
  // GROUP UPDATES
  // ======================================

  socket.on("group_updated", async data => {

    await loadGroups();

    if (
      activeType === "group" &&
      activeId === Number(data.group_id)
    ) {

      const updated = groups.find(
        group => Number(group.id) === activeId
      );

      if (!updated) {

        showWelcome();

      } else {

        setActiveHeader(
          updated.name,
          `${updated.member_count} members`,
          ""
        );
      }
    }
  });

  // ======================================
  // PROFILE
  // ======================================

  $("profileBtn").addEventListener("click", () => {

    $("profileMessage").textContent = "";

    $("usernameInput").value =
      app.dataset.meUsername || "";

    $("displayNameInput").value =
      app.dataset.meName || "";

    showModal("profileModal");
  });

  $("closeProfileModal").addEventListener(
    "click",
    () => hideModal("profileModal")
  );

  $("cancelProfile").addEventListener(
    "click",
    () => hideModal("profileModal")
  );

  $("saveProfile").addEventListener(
    "click",
    async () => {

      const formData = new FormData();

      formData.append(
        "username",
        $("usernameInput").value.trim()
      );

      formData.append(
        "display_name",
        $("displayNameInput").value.trim()
      );

      formData.append(
        "status",
        $("statusInput").value.trim()
      );

      const file = $("avatarInput").files[0];

      if (file) {
        formData.append("avatar", file);
      }

      try {
        const result = await api(
          "/api/profile",
          {
            method: "POST",
            body: formData
          }
        );

        const user = result.user;

        $("myDisplayName").textContent =
          user.display_name;

        $("myUsername").textContent =
          `@${user.username}`;

        $("myAvatar").innerHTML =
          user.avatar
            ? `
              <img
                src="${escapeHTML(user.avatar)}"
                alt=""
              >
            `
            : escapeHTML(
              user.display_name.charAt(0).toUpperCase()
            );

        app.dataset.meName =
          user.display_name;

        app.dataset.meUsername =
          user.username;

        hideModal("profileModal");

        $("avatarInput").value = "";

        toast("Profile updated!");

      } catch (error) {

        $("profileMessage").textContent =
          error.message;
      }
    }
  );

  // ======================================
  // THEME
  // ======================================

  function toggleTheme() {

    document.body.classList.toggle("light-theme");

    localStorage.setItem(
      "chatz-theme",
      document.body.classList.contains("light-theme")
        ? "light"
        : "dark"
    );
  }

  if (
    localStorage.getItem("chatz-theme") === "light"
  ) {
    document.body.classList.add("light-theme");
  }

  $("themeBtn").addEventListener(
    "click",
    toggleTheme
  );

  $("themeBtnMobile").addEventListener(
    "click",
    toggleTheme
  );

  // ======================================
  // KEYBOARD SHORTCUTS
  // ======================================

  document.addEventListener("keydown", event => {

    const tag =
      document.activeElement?.tagName;

    if (
      event.key === "/" &&
      !["INPUT", "TEXTAREA"].includes(tag)
    ) {
      event.preventDefault();

      $("userSearch").focus();
    }

    if (event.key === "Escape") {

      document.querySelectorAll(
        ".modal-backdrop:not([hidden])"
      ).forEach(modal => {
        hideModal(modal.id);
      });
    }
  });

  // ======================================
  // START
  // ======================================

  showWelcome();

  loadContacts("");

  loadGroups();

})();
