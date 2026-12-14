// The observer. Plain JavaScript, no library. Each page also works without it, except the
// live refresh, Add arm, and Copy from control on the launch form.
(function () {
  "use strict";

  // A click on a row or a cell with data-href opens that page. Links and buttons keep their job.
  document.addEventListener("click", function (event) {
    if (event.target.closest("a, button, input, textarea, label, summary")) return;
    var row = event.target.closest("[data-href]");
    if (row) window.location = row.getAttribute("data-href");
  });

  // While a run is in progress, the page reads the store again each few seconds.
  var running = document.body.getAttribute("data-running");
  if (running) {
    setInterval(function () {
      fetch(window.location.href, { cache: "no-store" }).then(function (r) { return r.text(); })
        .then(function (html) {
          var parsed = new DOMParser().parseFromString(html, "text/html");
          // The steady part outside the swapped region changes only by a reload: once it
          // differs, as when an arm's views appear at the start of its system, reload.
          var steady = document.querySelector("[data-steady]");
          var freshSteady = parsed.querySelector("[data-steady]");
          if (steady && freshSteady &&
              steady.getAttribute("data-steady") !== freshSteady.getAttribute("data-steady")) {
            window.location.reload();
            return;
          }
          var fresh = parsed.getElementById("content");
          if (fresh) {
            var current = document.getElementById("content");
            var open = Array.prototype.map.call(current.querySelectorAll("details[open][data-state-key]"),
              function (el) { return el.getAttribute("data-state-key"); });
            var scroll = {};
            current.querySelectorAll("[data-scroll-key]").forEach(function (el) {
              scroll[el.getAttribute("data-scroll-key")] = el.scrollTop;
            });
            current.innerHTML = fresh.innerHTML;
            current.querySelectorAll("details[data-state-key]").forEach(function (el) {
              if (open.indexOf(el.getAttribute("data-state-key")) >= 0) el.open = true;
            });
            current.querySelectorAll("[data-scroll-key]").forEach(function (el) {
              el.scrollTop = scroll[el.getAttribute("data-scroll-key")] || 0;
            });
          }
          if (!parsed.body.getAttribute("data-running")) window.location.reload();
        }).catch(function () {});
    }, Number(running) * 1000);
  }

  // The launch form: the arms by name. The rule is the harness's; the Check button asks it.
  var form = document.getElementById("launch");
  if (!form) return;

  var groupChoice = document.getElementById("group-choice");
  var groupName = document.getElementById("group-name");
  var groupDescription = document.getElementById("group-description-field");
  function showGroup() {
    var creating = groupChoice.value === "__new__";
    var selected = groupChoice.options[groupChoice.selectedIndex];
    groupName.readOnly = !creating;
    groupName.required = creating;
    if (!creating) groupName.value = selected.getAttribute("data-name") || "";
    groupDescription.hidden = !creating;
  }
  groupChoice.addEventListener("change", showGroup);
  showGroup();

  function showParams(arm) {
    // Each section shows the params of its chosen form only.
    arm.querySelectorAll(".section").forEach(function (section) {
      var chosen = {};
      section.querySelectorAll("input[type=radio]:checked").forEach(function (i) { chosen[i.value] = true; });
      section.querySelectorAll(".params").forEach(function (params) {
        params.hidden = chosen[params.getAttribute("data-form")] !== true;
      });
    });
  }

  function names() {
    return Array.prototype.map.call(form.querySelectorAll(".arm"), function (arm) {
      return arm.getAttribute("data-arm");
    });
  }

  function rename(arm, name) {
    // The fields of one editor take the new name; the hidden `arms` field follows.
    var old = arm.getAttribute("data-arm");
    arm.querySelectorAll("[name]").forEach(function (input) {
      input.name = input.name.replace("arm." + old + ".", "arm." + name + ".");
    });
    arm.setAttribute("data-arm", name);
    document.getElementById("arms").value = names().join(",");
  }

  function copyFromControl(arm) {
    var control = form.querySelector(".arm");
    var name = arm.getAttribute("data-arm");
    var controlName = control.getAttribute("data-arm");
    control.querySelectorAll("[name]").forEach(function (input) {
      var twin = arm.querySelector('[name="' + input.name.replace("arm." + controlName + ".", "arm." + name + ".") + '"]' +
        (input.type === "radio" ? '[value="' + CSS.escape(input.value) + '"]' : ""));
      if (!twin) return;
      if (input.type === "radio") twin.checked = input.checked; else twin.value = input.value;
    });
    showParams(arm);
  }

  function wire(arm) {
    var field = arm.querySelector(".arm-name");
    field.addEventListener("change", function () {
      if (field.checkValidity() && field.value && names().indexOf(field.value) < 0) rename(arm, field.value);
      else field.value = arm.getAttribute("data-arm");
    });
    var copy = arm.querySelector(".copy-control");
    if (copy) copy.addEventListener("click", function () { copyFromControl(arm); });
    var remove = arm.querySelector(".remove-arm");
    if (remove) remove.addEventListener("click", function () {
      arm.remove();
      document.getElementById("arms").value = names().join(",");
    });
    arm.addEventListener("change", function () { showParams(arm); });
    showParams(arm);
  }

  document.getElementById("add-arm").addEventListener("click", function () {
    var control = form.querySelector(".arm");
    var clone = control.cloneNode(true);
    var count = names().length;
    var name = "arm" + count;
    while (names().indexOf(name) >= 0) name = "arm" + (++count);
    clone.querySelector("h3").innerHTML =
      '<input type="text" class="arm-name" pattern="[a-z][a-z0-9_-]*" title="[a-z][a-z0-9_-]*"> ' +
      '<button type="button" class="copy-control">Copy from control</button> ' +
      '<button type="button" class="remove-arm">Remove arm</button>';
    clone.querySelector(".arm-name").value = name;
    // Give the cloned radios unique names before they enter the document. Otherwise their
    // checked values clear the control's radios while the two editors share a group name.
    rename(clone, name);
    document.getElementById("editors").appendChild(clone);
    document.getElementById("arms").value = names().join(",");
    copyFromControl(clone);
    wire(clone);
  });
  form.querySelectorAll(".arm").forEach(wire);

  function stageNames() {
    return Array.prototype.map.call(form.querySelectorAll(".stage"), function (stage) {
      return stage.getAttribute("data-stage");
    });
  }
  var promptData = document.getElementById("builder-prompts");
  var builderPrompts = promptData ? JSON.parse(promptData.textContent) : [];
  var requirementData = document.getElementById("requirement-drafts");
  var requirementDrafts = requirementData ? JSON.parse(requirementData.textContent) : [];
  function wireDraft(stage, choiceClass, fieldName, drafts) {
    var choice = stage.querySelector(choiceClass);
    var field = stage.querySelector('textarea[name$=".' + fieldName + '"]');
    if (!choice) return;
    choice.addEventListener("change", function () {
      var draft = drafts.find(function (item) { return item.id === choice.value; });
      if (draft) field.value = draft.text;
    });
    field.addEventListener("input", function () { choice.value = ""; });
  }
  function wireStage(stage) {
    var field = stage.querySelector(".stage-name");
    wireDraft(stage, ".prompt-choice", "task", builderPrompts);
    wireDraft(stage, ".requirement-choice", "task_requirements", requirementDrafts);
    field.addEventListener("change", function () {
      var old = stage.getAttribute("data-stage");
      var name = field.value;
      if (!field.checkValidity() || !name || stageNames().filter(function (x) { return x === name; }).length) {
        field.value = old;
        return;
      }
      stage.querySelectorAll("[name]").forEach(function (input) {
        input.name = input.name.replace("stage." + old + ".", "stage." + name + ".");
      });
      stage.setAttribute("data-stage", name);
      document.getElementById("stages").value = stageNames().join(",");
    });
  }
  form.querySelectorAll(".stage").forEach(wireStage);
  document.getElementById("add-stage").addEventListener("click", function () {
    var first = form.querySelector(".stage");
    var clone = first.cloneNode(true);
    var number = stageNames().length + 1;
    var name = "stage-" + number;
    while (stageNames().indexOf(name) >= 0) name = "stage-" + (++number);
    clone.setAttribute("data-stage", name);
    clone.querySelector(".stage-name").value = name;
    clone.querySelector("h3").firstChild.textContent = "Stage " + number + " ";
    clone.querySelectorAll("[name]").forEach(function (input) {
      input.name = input.name.replace("stage." + first.getAttribute("data-stage") + ".", "stage." + name + ".");
      input.value = "";
    });
    document.getElementById("stage-editors").appendChild(clone);
    document.getElementById("stages").value = stageNames().join(",");
    wireStage(clone);
  });
})();
