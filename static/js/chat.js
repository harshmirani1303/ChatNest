
(() => {
  "use strict";

  const app = document.getElementById("app");

  if (!app) return;

  const myId = Number(app.dataset.me);

  let myName = app.dataset.meName || "You";

  const socket = io({
    transports: ["polling", "websocket"]
  });

  const $ = selector => document.querySelector(selector);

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
  let typingTimer = null;
  let toastTimer = null;


  // ======================================
  // HELPERS
  // ======================================

  function escapeHTML(value) {
    return String(value).replace(/[&<>"']/g, character => ({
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


  function showToast(message) {
    const toast = $("#toast");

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
                <p>Your messages with this person will appear here.</p>
            </div>
        `;
  }


  // ======================================
  // DISPLAY MESSAGE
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
            <div class="message-avatar">
                ${escapeHTML(initial)}
            </div>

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
  // LOAD MESSAGE HISTORY
  // ======================================

  async function loadMessages() {

    if (!selectedUser) return;

    messages.innerHTML = `
            <div class="loading-state">
                <span></span> Loading conversation…
            </div>
        `;

    try {

      const response = await fetch(
        `/api/messages/${selectedUser.id}`,
        {
          credentials: "same-origin",
          headers: {
            "Accept": "application/json"
          }
        }
      );

      if (!response.ok) {
        throw new Error("Unable to load messages.");
      }

      const data = await response.json();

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
  // SELECT CONTACT
  // ======================================

  async function selectUser(button) {

    const id = Number(button.dataset.id);

    if (!Number.isSafeInteger(id)) return;

    selectedUser = {
      id,
      name: button.dataset.display ||
        button.querySelector("b")?.textContent ||
        "Contact",
      username: button.dataset.username || ""
    };

    document.querySelectorAll(".user-item").forEach(item => {
      item.classList.toggle(
        "active",
        Number(item.dataset.id) === id
      );
    });

    activeName.textContent = selectedUser.name;

    activeAvatar.textContent =
      selectedUser.name.charAt(0).toUpperCase();

    activeStatus.textContent = onlineUsers.has(id)
      ? "Online now"
      : "@" + selectedUser.username;

    input.disabled = false;
    sendButton.disabled = false;

    input.placeholder = "Message " + selectedUser.name + "…";

    typingLine.textContent = "";

    $("#profileEmpty").hidden = true;
    $("#contactProfile").hidden = false;

    $("#profileAvatar").textContent =
      selectedUser.name.charAt(0).toUpperCase();

    $("#profileName").textContent = selectedUser.name;

    $("#profileUsername").textContent =
      "@" + selectedUser.username;

    $("#profileStatus").textContent =
      onlineUsers.has(id) ? "Online now" : "Offline";

    $("#profilePresence").classList.toggle(
      "online",
      onlineUsers.has(id)
    );

    await loadMessages();

    input.focus();
  }


  // ======================================
  // CONTACT CLICK
  // ======================================

  userList?.addEventListener("click", event => {

    const button = event.target.closest(".user-item");

    if (button) selectUser(button);

  });


  // ======================================
  // SEARCH
  // ======================================

  $("#userSearch")?.addEventListener("input", event => {

    const query = event.target.value.trim().toLowerCase();

    document.querySelectorAll(".user-item").forEach(button => {

      const searchable =
        `${button.dataset.name || ""} ${button.dataset.username || ""}`;

      button.hidden = !searchable.includes(query);

    });

  });


  // ======================================
  // NEW CHAT BUTTON
  // ======================================

  $("#newChatBtn")?.addEventListener("click", () => {

    $("#userSearch").focus();

    $("#userSearch").placeholder = "Search for someone…";

  });


  // ======================================
  // NAVIGATION
  // ======================================

  function setView(view) {

    const groups = view === "groups";

    $("#userList").hidden = groups;

    $("#groupsView").hidden = !groups;

    $("#contactsTitle").textContent = groups
      ? "GROUPS"
      : view === "friends"
        ? "PEOPLE"
        : "YOUR PEOPLE";

    document.querySelectorAll("[data-view]").forEach(button => {

      button.classList.toggle(
        "active",
        button.dataset.view === view
      );

    });

    $("#userSearch").disabled = groups;

    $("#userSearch").placeholder = groups
      ? "Groups are not available yet"
      : "Search people...";
  }


  document.querySelectorAll("[data-view]").forEach(button => {

    button.addEventListener("click", () => {
      setView(button.dataset.view);
    });

  });


  // ======================================
  // SEND MESSAGE
  // ======================================

  composer.addEventListener("submit", event => {

    event.preventDefault();

    const body = input.value.trim();

    if (!selectedUser || !body) return;

    if (!socket.connected) {

      typingLine.textContent =
        "Reconnecting… message not sent yet.";

      return;
    }

    socket.emit("send_message", {
      recipient_id: selectedUser.id,
      body
    });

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

    if (selectedUser && socket.connected) {

      socket.emit("typing", {
        recipient_id: selectedUser.id
      });

    }

  });


  // ======================================
  // RECEIVE MESSAGE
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

      dot?.setAttribute(
        "aria-label",
        online ? "Online" : "Offline"
      );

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
  // TYPING INDICATOR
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
  // THEME
  // ======================================

  function toggleTheme() {

    document.body.classList.toggle("light");

    const theme = document.body.classList.contains("light")
      ? "light"
      : "dark";

    try {
      localStorage.setItem("chatz-theme", theme);
    } catch (_) { }

  }


  try {

    if (localStorage.getItem("chatz-theme") === "light") {
      document.body.classList.add("light");
    }

  } catch (_) { }


  $("#themeBtn")?.addEventListener("click", toggleTheme);

  $("#themeBtnMobile")?.addEventListener("click", toggleTheme);


  // ======================================
  // PROFILE MODAL
  // ======================================

  const modal = $("#profileModal");

  function closeModal() {
    modal.hidden = true;
  }


  $("#profileBtn")?.addEventListener("click", () => {

    $("#displayNameInput").value =
      $("#myDisplayName").textContent;

    $("#profileMessage").textContent = "";

    modal.hidden = false;

    $("#displayNameInput").focus();

  });


  $("#closeProfileModal")?.addEventListener("click", closeModal);

  $("#cancelProfile")?.addEventListener("click", closeModal);


  modal?.addEventListener("click", event => {

    if (event.target === modal) closeModal();

  });


  document.addEventListener("keydown", event => {

    if (event.key === "Escape" && !modal.hidden) {
      closeModal();
    }

    if (
      event.key === "/" &&
      !["INPUT", "TEXTAREA"].includes(document.activeElement.tagName)
    ) {
      event.preventDefault();
      $("#userSearch").focus();
    }

  });


  // ======================================
  // SAVE PROFILE
  // ======================================

  $("#saveProfile")?.addEventListener("click", async () => {

    const name = $("#displayNameInput").value.trim();

    const token =
      document.querySelector('meta[name="csrf-token"]')?.content || "";

    const message = $("#profileMessage");

    if (name.length < 2 || name.length > 40) {

      message.textContent =
        "Display name must be 2-40 characters.";

      return;
    }

    const button = $("#saveProfile");

    button.disabled = true;

    message.textContent = "Saving…";

    try {

      const response = await fetch("/api/profile", {

        method: "POST",

        credentials: "same-origin",

        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": token
        },

        body: JSON.stringify({
          display_name: name
        })

      });

      const result = await response.json();

      if (!response.ok) {
        throw new Error(result.error || "Could not update profile.");
      }

      myName = result.display_name;

      app.dataset.meName = result.display_name;

      $("#myDisplayName").textContent = result.display_name;

      message.textContent = "Profile updated.";

      showToast("Your display name has been updated.");

      setTimeout(closeModal, 650);

    } catch (error) {

      message.textContent = error.message;

    } finally {

      button.disabled = false;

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

})();
