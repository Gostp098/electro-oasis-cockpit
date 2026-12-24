/** @odoo-module **/

import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

// one colour per meaning: red = act now, orange = to watch, green = fine, grey = information
const SEVERITY_CLASS = { high: "danger", medium: "warning", low: "secondary" };
const LEVEL_CLASS = { out: "danger", act: "danger", watch: "warning", ok: "success", none: "secondary" };

export class SeasonCockpitDashboard extends Component {
    static template = "season_cockpit.Dashboard";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.state = useState({ data: null, busy: false });
        onWillStart(() => this.load());
    }

    async load() {
        this.state.data = await this.orm.call("season.cockpit.dashboard", "get_data", []);
    }

    sevClass(severity) {
        return SEVERITY_CLASS[severity] || "secondary";
    }

    levelClass(level) {
        return LEVEL_CLASS[level] || "secondary";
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

    openAlerts(filter) {
        const context = { search_default_open: 1 };
        if (filter) {
            context[`search_default_${filter}`] = 1;
        }
        this.action.doAction("season_cockpit.action_alert", { additionalContext: context });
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

    openList(xmlid) {
        this.action.doAction(xmlid);
    }
}

registry.category("actions").add("season_cockpit.dashboard", SeasonCockpitDashboard);
