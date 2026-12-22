/** @odoo-module **/

import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { _t } from "@web/core/l10n/translation";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";

export class SeasonCockpitDashboard extends Component {
    static template = "season_cockpit.Dashboard";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.state = useState({ data: null, busy: false });
        onWillStart(() => this.load());
    }

    async load() {
        this.state.data = await this.orm.call("season.cockpit.dashboard", "get_data", []);
    }

    open(model, id) {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: model,
            res_id: id,
            views: [[false, "form"]],
            target: "current",
        });
    }

    async review(ev, alertId, method) {
        ev.stopPropagation();
        await this.orm.call("season.cockpit.alert", method, [[alertId]]);
        await this.load();
    }

    async draftPo(ev, alertId) {
        ev.stopPropagation();
        const action = await this.orm.call("season.cockpit.alert", "action_draft_po", [[alertId]]);
        if (action) {
            await this.action.doAction(action, { onClose: () => this.load() });
        }
    }

    async discount(ev, alertId) {
        ev.stopPropagation();
        const action = await this.orm.call("season.cockpit.alert", "action_discount", [[alertId]]);
        if (action) {
            await this.action.doAction(action, { onClose: () => this.load() });
        }
    }

    async recalculate() {
        this.state.busy = true;
        try {
            await this.action.doAction("season_cockpit.action_recalculate");
            await this.load();
        } finally {
            this.state.busy = false;
        }
    }

    sendDigest() {
        this.dialog.add(ConfirmationDialog, {
            title: _t("Send the summary now"),
            body: _t("Send the summary to the users to notify now?"),
            confirm: async () => {
                this.state.busy = true;
                try {
                    const action = await this.orm.call("season.cockpit.digest", "action_send_now", []);
                    await this.action.doAction(action);
                } finally {
                    this.state.busy = false;
                }
            },
            cancel: () => {},
        });
    }

    mlTitle(ready) {
        return ready
            ? _t("Off: rules. On: ML. The alerts are recalculated at once.")
            : _t("Train the ML models first (Configuration → Rules vs ML).");
    }

    async toggleMl(ev, kind) {
        const input = ev.target;
        const on = input.checked;
        this.state.busy = true;
        try {
            await this.orm.call("season.cockpit.dashboard", "set_ml", [kind, on]);
        } catch (e) {
            input.checked = !on;     // Odoo refused (no model, too few months): the switch goes back
            throw e;                 // and Odoo shows its message
        } finally {
            await this.load();
            this.state.busy = false;
        }
    }

    openList(xmlid) {
        this.action.doAction(xmlid);
    }
}

registry.category("actions").add("season_cockpit.dashboard", SeasonCockpitDashboard);
