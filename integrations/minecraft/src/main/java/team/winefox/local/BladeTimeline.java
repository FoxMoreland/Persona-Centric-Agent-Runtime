package team.winefox.local;

import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.item.ItemStack;
import net.neoforged.bus.api.Event;
import net.neoforged.bus.api.EventPriority;
import net.neoforged.fml.ModList;
import net.neoforged.neoforge.common.NeoForge;
import net.neoforged.neoforge.event.tick.EntityTickEvent;

import java.lang.reflect.Method;

/** Complete the native item's delayed frames on a maid that has no player inventory ticker. */
final class BladeTimeline {
    private EntityMaid actor;
    private LivingEntity target;
    private ItemStack item = ItemStack.EMPTY;
    private int started;
    private int observed;
    private boolean registered;

    BladeTimeline() {
        if (!ModList.get().isLoaded("slashblade") || ModList.get().isLoaded("true_power_of_maid")) return;
        try {
            var event = Class.forName("mods.flammpfeil.slashblade.event.SlashBladeEvent$UpdateEvent",
                    false, getClass().getClassLoader()).asSubclass(Event.class);
            Method entity = event.getMethod("getEntity");
            Method selected = event.getMethod("isSelected");
            NeoForge.EVENT_BUS.addListener(EventPriority.HIGHEST, true, event, e -> {
                if (actor == null) return;
                try {
                    if (actor == entity.invoke(e) && (boolean) selected.invoke(e)) observed = actor.tickCount;
                } catch (ReflectiveOperationException | LinkageError ex) {
                    registered = false;
                }
            });
            NeoForge.EVENT_BUS.addListener(EventPriority.LOWEST, this::afterTick);
            registered = true;
        } catch (ReflectiveOperationException | LinkageError | ClassCastException ignored) {
            // An unfamiliar optional API cannot establish whether another adapter ran this frame.
        }
    }

    boolean follow(EntityMaid maid, ItemStack blade, LivingEntity focus) {
        if (!registered) return false;
        clear();
        actor = maid;
        item = blade;
        target = focus;
        started = actor.tickCount;
        observed = started;
        return true;
    }

    void clear() {
        if (!item.isEmpty()) WorkEquipment.target(item, null);
        actor = null;
        target = null;
        item = ItemStack.EMPTY;
    }

    private void afterTick(EntityTickEvent.Post e) {
        EntityMaid maid = actor;
        if (maid == null || e.getEntity() != maid) return;
        int age = maid.tickCount - started;
        if (!registered || age > 40 || !maid.isAlive() || maid.getMainHandItem() != item
                || maid.level().isClientSide() || MaidWork.forMaid(maid) == null) {
            clear();
            return;
        }
        if (age <= 0 || observed == maid.tickCount) return;
        if (age <= 4 && target != null && target.isAlive() && target.level() == maid.level()) {
            maid.getLookControl().setLookAt(target, 45, 45);
        }
        observed = maid.tickCount;
        item.inventoryTick(maid.level(), maid, 0, true);
    }
}
