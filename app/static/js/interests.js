"use strict";

function showReaderInterests(panel, data, onComplete) {
    const onboarding = panel.dataset.onboarding === "true";
    const form = panel.querySelector("form");
    const options = panel.querySelector(".interests-options");
    const counter = panel.querySelector(".interests-count");
    const error = panel.querySelector(".form-error");
    const save = panel.querySelector("[type=submit]");
    const secondary = panel.querySelector("[data-interests-secondary]");
    const saved = new Set(data.category_ids);
    let pending = false;

    const inputs = data.categories.map(({ id, title }) => {
        const input = document.createElement("input");
        input.type = "checkbox";
        input.value = id;
        input.checked = saved.has(id);
        const label = document.createElement("label");
        label.className = "interests-option";
        label.append(input, document.createTextNode(title));
        options.append(label);
        return input;
    });

    function updateControls() {
        const count = inputs.filter(input => input.checked).length;
        counter.textContent = inputs.length < 2
            ? "Пока в каталоге меньше двух разделов."
            : `Выбрано: ${count} из 3`;
        inputs.forEach(input => { input.disabled = pending || (count === 3 && !input.checked); });
        save.disabled = pending || count < 2 || count > 3;
        secondary.disabled = pending;
        secondary.hidden = !onboarding && saved.size === 0;
    }

    async function submit(path, options) {
        if (pending) return;
        error.textContent = "";
        pending = true;
        updateControls();
        try {
            await apiFetch(path, { ...options, auth: "required" });
        } catch (err) {
            error.textContent = err.status === 422 && typeof err.detail === "string"
                ? err.detail : "Не удалось обновить интересы. Попробуйте ещё раз.";
            pending = false;
            updateControls();
            return;
        }
        onComplete();
    }

    const saveSelection = categoryIds => submit("/users/me/interests", {
        method: "PUT", json: { category_ids: categoryIds },
    });

    form.addEventListener("change", updateControls);
    form.addEventListener("submit", event => {
        event.preventDefault();
        if (!save.disabled) {
            saveSelection(inputs.filter(input => input.checked).map(input => Number(input.value)));
        }
    });
    secondary.addEventListener("click", () => {
        if (onboarding) {
            submit("/users/me/interests/skip", { method: "POST" });
        } else {
            saveSelection([]);
        }
    });
    updateControls();
    panel.hidden = false;
}
