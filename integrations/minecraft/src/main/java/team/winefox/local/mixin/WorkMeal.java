package team.winefox.local.mixin;

import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import com.github.tartaricacid.touhoulittlemaid.entity.task.meal.DefaultMaidWorkMeal;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.item.ItemStack;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;
import team.winefox.local.WorkGoods;

@Mixin(value=DefaultMaidWorkMeal.class,remap=false)
abstract class WorkMeal {
    @Inject(method="canMaidEat",at=@At("HEAD"),cancellable=true)
    private void pcar$keepGoods(EntityMaid m,ItemStack stack,InteractionHand hand,CallbackInfoReturnable<Boolean> ci){
        if(WorkGoods.eating(m,stack))ci.setReturnValue(false);
    }
}
