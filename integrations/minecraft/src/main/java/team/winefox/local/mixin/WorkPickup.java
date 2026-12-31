package team.winefox.local.mixin;

import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import net.minecraft.world.entity.item.ItemEntity;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Unique;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;
import team.winefox.local.WorkGoods;

@Mixin(value=EntityMaid.class,remap=false)
abstract class WorkPickup {
    @Unique private int pcar$count;
    @Inject(method="pickupItem",at=@At("HEAD"))
    private void pcar$initial(ItemEntity it,boolean simulate,CallbackInfoReturnable<Boolean> ci){
        if(!simulate)pcar$count=it.getItem().getCount();
    }
    @Inject(method="pickupItem",at=@At("RETURN"))
    private void pcar$collected(ItemEntity it,boolean simulate,CallbackInfoReturnable<Boolean> ci){
        if(!simulate && Boolean.TRUE.equals(ci.getReturnValue()))WorkGoods.took((EntityMaid)(Object)this,it,pcar$count);
    }
}
