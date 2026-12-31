package team.winefox.local.mixin;

import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import com.github.tartaricacid.touhoulittlemaid.entity.task.*;
import net.minecraft.core.BlockPos;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.level.block.state.BlockState;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;
import team.winefox.local.WorkGoods;

@Mixin(value={TaskNormalFarm.class,TaskSugarCane.class,TaskMelon.class,TaskCocoa.class,TaskGrass.class,TaskSnow.class},remap=false)
abstract class WorkFarm {
    @Inject(method="canHarvest",at=@At("HEAD"),cancellable=true)
    private void pcar$crop(EntityMaid maid,BlockPos pos,BlockState state,CallbackInfoReturnable<Boolean> ci){
        if(!WorkGoods.crop(maid,pos,state))ci.setReturnValue(false);
    }

    @Inject(method="canPlant",at=@At("HEAD"),cancellable=true)
    private void pcar$seed(EntityMaid maid,BlockPos pos,BlockState state,ItemStack seed,CallbackInfoReturnable<Boolean> ci){
        if(!WorkGoods.seed(maid,seed))ci.setReturnValue(false);
    }

    @Inject(method="harvest",at=@At("HEAD"),cancellable=true)
    private void pcar$before(EntityMaid maid,BlockPos pos,BlockState state,CallbackInfo ci){
        if(!WorkGoods.crop(maid,pos,state)){ci.cancel();return;}
        WorkGoods.beginHarvest(maid,state);
    }

    @Inject(method="harvest",at=@At("RETURN"))
    private void pcar$after(EntityMaid maid,BlockPos pos,BlockState state,CallbackInfo ci){
        WorkGoods.harvested(maid,pos,state);
    }

    @Inject(method="plant",at=@At("HEAD"),cancellable=true)
    private void pcar$beginPlant(EntityMaid maid,BlockPos pos,BlockState state,ItemStack seed,CallbackInfoReturnable<ItemStack> ci){
        if(!WorkGoods.seed(maid,seed)){ci.setReturnValue(seed);return;}
        WorkGoods.beforePlant(maid,pos);
    }
    @Inject(method="plant",at=@At("RETURN"))
    private void pcar$afterPlant(EntityMaid maid,BlockPos pos,BlockState state,ItemStack seed,CallbackInfoReturnable<ItemStack> ci){
        WorkGoods.planted(maid,pos);
    }
}
